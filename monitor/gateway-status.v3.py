#!/usr/bin/env python3
"""Retrieve gateway status by listing all gateways first."""

import argparse
import csv
import html
import json
import logging
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import TypedDict

import requests
from openpyxl import load_workbook

TOKEN_REFRESH_MARGIN = 30  # seconds before expiry to proactively refresh
PAGE_SIZE = 100
DUMP_PATH = Path("all.json")
HTML_DUMP_PATH = Path("gateway-status.html")
CSS_DUMP_PATH = Path("gateway-status.v2.css")
SUSPENDED_CACHE_PATH = Path("suspended.csv")
UPLINKS_CACHE_PATH = Path("uplinks.csv")
UUID_COLUMN_NAMES = ("LRR-UUID", "lrrUUID")
UUID_COLUMN_NAME = " / ".join(UUID_COLUMN_NAMES)
EUI_COLUMN_NAMES = ("EUI", "GwEui")
#PREFIXES = ("647FDA", "7076FF", "7276FF")
PREFIXES = ("647FDA", "0016C0", "1C497B", "7076FF", "000800")
LOG_FORMAT = "%(asctime)s : %(levelname)s :  %(message)s"
OUTPUT_LOG = "gateway-status.v3.log"

logging.basicConfig(
    format=LOG_FORMAT,
    level=logging.INFO,
    datefmt="%Y-%m-%dT%H:%M:%S%z",
    handlers=[
        RotatingFileHandler(OUTPUT_LOG, backupCount=5, maxBytes=10485760),
        logging.StreamHandler(),
    ],
)

log = logging.getLogger(__name__)


class ServiceAccountConfig(TypedDict):
    np: str
    partner_type: str
    partner_id: str
    client_id: str
    client_secret: str
    files: list[str]


def load_config(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


class TokenManager:
    """Fetches and transparently refreshes the Bearer token."""

    def __init__(self, hostname, client_id, client_secret, service_account_name=None):
        self._hostname = hostname
        self._client_id = client_id
        self._client_secret = client_secret
        self._service_account_name = service_account_name or normalize_np_name(client_id.split("/", 1)[0])
        self._token = None
        self._expires_at = 0.0  # monotonic timestamp

    @property
    def token(self):
        if time.monotonic() >= self._expires_at:
            self._refresh()
        return self._token

    def _refresh(self):
        self._token, expires_in = request_client_credentials_token(
            self._hostname,
            self._client_id,
            self._client_secret,
            self._service_account_name,
        )
        self._expires_at = time.monotonic() + expires_in - TOKEN_REFRESH_MARGIN


def request_json(request: urllib.request.Request, error_context: str) -> dict:
    try:
        with urllib.request.urlopen(request) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        error = Exception(f"{error_context} {e.code}: {e.read().decode()}")
        error.status_code = e.code
        raise error from e


def is_http_503(error: Exception) -> bool:
    return getattr(error, "status_code", None) == 503


def request_client_credentials_token(
    hostname: str,
    client_id: str,
    client_secret: str,
    service_account_name: str,
) -> tuple[str, int]:
    url = f"https://{hostname}/admins-auth/protocol/openid-connect/token"
    data = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "grant_type": "client_credentials",
    }).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    body = request_json(req, f"{service_account_name} token error")
    return body["access_token"], int(body.get("expires_in", 300))


def dump_gateway_status(payload: dict) -> None:
    with DUMP_PATH.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")


def format_duration(total_seconds: float) -> str:
    rounded_seconds = int(round(total_seconds))
    minutes, seconds = divmod(rounded_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def format_percentage(numerator: int, denominator: int) -> str:
    if denominator <= 0:
        return "0.0%"
    return f"{(numerator / denominator) * 100:.1f}%"


def initialize_prefix_counts() -> dict[str, dict[str, int]]:
    return {prefix: {"suspended": 0, "total": 0} for prefix in PREFIXES}


def normalize_np_name(value: str) -> str:
    normalized = value.strip()
    if normalized.startswith("sup-"):
        return normalized[4:]
    return normalized


def has_operator_credentials(creds: dict) -> bool:
    operator_client_id = str(creds.get("ope_said") or "").strip()
    operator_client_secret = str(creds.get("ope_sasecret") or "").strip()
    return bool(operator_client_id and operator_client_secret)


def normalize_service_account_files(files: object, index: int) -> list[str]:
    if files is None:
        return []
    if not isinstance(files, list):
        raise ValueError(f"Service account #{index} field 'files' must be a list")

    normalized_files = []
    for file_index, file_name in enumerate(files, start=1):
        normalized_file_name = str(file_name).strip()
        if not normalized_file_name:
            raise ValueError(
                f"Service account #{index} file entry #{file_index} must be a non-empty string"
            )
        normalized_files.append(normalized_file_name)
    return normalized_files


def normalize_service_accounts(creds: dict) -> list[ServiceAccountConfig]:
    service_accounts = creds.get("service_accounts")
    if service_accounts is not None:
        if not isinstance(service_accounts, list) or not service_accounts:
            raise ValueError("'credentials.service_accounts' must be a non-empty list")

        normalized_accounts = []
        for index, service_account in enumerate(service_accounts, start=1):
            raw_np_name = str(service_account.get("np") or "").strip()
            raw_sub_id = str(service_account.get("sub") or "").strip()
            np_name = normalize_np_name(raw_np_name or raw_sub_id)
            partner_type = "sub" if raw_sub_id else "sup"
            partner_id = raw_sub_id or raw_np_name
            client_id = str(service_account.get("client_id") or "").strip()
            client_secret = str(service_account.get("client_secret") or "").strip()
            files = normalize_service_account_files(service_account.get("files"), index)

            has_direct_credentials = bool(client_id and client_secret)
            has_partial_direct_credentials = bool(client_id or client_secret) and not has_direct_credentials
            if has_partial_direct_credentials:
                raise ValueError(
                    f"Service account #{index} must define both 'client_id' and 'client_secret'"
                )
            if not np_name or not partner_id:
                raise ValueError(f"Service account #{index} must define 'np' or 'sub'")
            if not has_direct_credentials and not has_operator_credentials(creds):
                raise ValueError(
                    f"Service account #{index} must define direct credentials or top-level "
                    "'ope_said' and 'ope_sasecret'"
                )

            normalized_accounts.append(
                {
                    "np": np_name,
                    "partner_type": partner_type,
                    "partner_id": partner_id,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "files": files,
                }
            )
        return normalized_accounts

    client_id = str(creds.get("client_id") or "").strip()
    client_secret = str(creds.get("client_secret") or "").strip()
    if not client_id or not client_secret:
        raise ValueError(
            "Credentials must define either 'service_accounts' or both 'client_id' and 'client_secret'"
        )

    np_name = normalize_np_name(str(creds.get("np") or client_id.split("/", 1)[0]))
    partner_type = "sub" if str(creds.get("sub") or "").strip() else "sup"
    return [{
        "np": np_name,
        "partner_type": partner_type,
        "partner_id": str(creds.get("sub") or creds.get("np") or client_id.split("/", 1)[0]).strip(),
        "client_id": client_id,
        "client_secret": client_secret,
        "files": [],
    }]


def load_discovered_service_accounts(config_path: Path) -> list[ServiceAccountConfig]:
    multi_account_configs = []
    single_account_configs = []

    for candidate in sorted(config_path.parent.glob("*.json")):
        if candidate.name == "all.json":
            continue
        try:
            candidate_config = load_config(str(candidate))
            candidate_creds = candidate_config["credentials"]
            candidate_accounts = normalize_service_accounts(candidate_creds)
        except (KeyError, ValueError, json.JSONDecodeError, OSError):
            continue

        if candidate_creds.get("service_accounts") is not None:
            multi_account_configs.append(candidate_accounts)
        else:
            single_account_configs.append(candidate_accounts)

    discovered = {}
    for account_group in multi_account_configs + single_account_configs:
        for account in account_group:
            discovered.setdefault(account["np"], account)
    return list(discovered.values())


def get_paginated_gateway_status(url: str, token: str, service_account_name: str) -> dict:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    page_after = None
    first_page = None
    briefs = []

    cpt = 1
    while True:
        params = {"sort": "lrrID,asc", "pageSize": PAGE_SIZE}
        if page_after is not None:
            params["pageAfter"] = page_after
        log.info("%s GW page %s", service_account_name, cpt)
        resp = requests.get(url, headers=headers, params=params)
        resp.raise_for_status()
        payload = resp.json()

        if first_page is None:
            first_page = payload

        page_briefs = payload.get("briefs")
        if not isinstance(page_briefs, list):
            raise ValueError("Unexpected response: 'briefs' is missing or not a list")

        briefs.extend(page_briefs)
        cpt += 1
        if not payload.get("more"):
            break

        page_after = (payload.get("cursors") or {}).get("last")
        if not page_after:
            raise ValueError("Unexpected response: pagination cursor is missing")

    result = dict(first_page)
    result["briefs"] = briefs
    result["retrievedCount"] = len(briefs)
    return result


def get_all_gateway_status(hostname: str, token: str, service_account_name: str) -> dict:
    url = f"https://{hostname}/thingpark/wireless/rest/partners/mine/bss"
    return get_paginated_gateway_status(url, token, service_account_name)


def get_all_gateway_status_for_supplier(
    hostname: str,
    token: str,
    partner_type: str,
    partner_id: str,
    service_account_name: str,
) -> dict:
    url = f"https://{hostname}/thingpark/wireless/rest/partners/id:{partner_type}:{partner_id}/bss"
    return get_paginated_gateway_status(url, token, service_account_name)


def get_gateway_statuses_with_operator_token(
    hostname: str,
    operator_token: str,
    service_accounts: list[ServiceAccountConfig],
) -> tuple[dict, dict[str, dict]]:
    aggregated_briefs = []
    service_account_payloads = {}

    for service_account in service_accounts:
        np_name = service_account["np"]
        try:
            account_status = get_all_gateway_status_for_supplier(
                hostname,
                operator_token,
                service_account["partner_type"],
                service_account["partner_id"],
                np_name,
            )
        except requests.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else None
            if status_code != 503:
                raise
            log.error("%s gateway pull returned HTTP 503; continuing with ICS status", np_name)
            account_status = {"briefs": [], "retrievedCount": 0, "_gateway_pull_failed": True}
        service_account_payloads[np_name] = account_status

        for brief in account_status.get("briefs", []):
            if not isinstance(brief, dict):
                continue
            merged_brief = dict(brief)
            merged_brief["_np"] = np_name
            aggregated_briefs.append(merged_brief)

    aggregated_status = {
        "briefs": aggregated_briefs,
        "retrievedCount": len(aggregated_briefs),
        "serviceAccounts": [
            {
                "np": np_name,
                "retrievedCount": payload.get("retrievedCount", len(payload.get("briefs", []))),
            }
            for np_name, payload in service_account_payloads.items()
        ],
    }
    dump_gateway_status(aggregated_status)
    return aggregated_status, service_account_payloads


def get_all_gateway_statuses(
    hostname: str,
    creds: dict,
    service_accounts: list[ServiceAccountConfig],
) -> tuple[dict, dict[str, dict]]:
    operator_client_id = str(creds.get("ope_said") or "").strip()
    operator_client_secret = str(creds.get("ope_sasecret") or "").strip()
    if operator_client_id and operator_client_secret:
        operator_token_mgr = TokenManager(
            hostname,
            operator_client_id,
            operator_client_secret,
            "operator",
        )
        try:
            operator_token = operator_token_mgr.token
        except Exception as e:
            if not is_http_503(e):
                raise
            log.error("Operator token request returned HTTP 503; continuing with ICS status")
            service_account_payloads = {
                account["np"]: {
                    "briefs": [],
                    "retrievedCount": 0,
                    "_gateway_pull_failed": True,
                }
                for account in service_accounts
            }
            aggregated_status = {
                "briefs": [],
                "retrievedCount": 0,
                "serviceAccounts": [
                    {"np": np_name, "retrievedCount": 0}
                    for np_name in service_account_payloads
                ],
            }
            dump_gateway_status(aggregated_status)
            return aggregated_status, service_account_payloads
        return get_gateway_statuses_with_operator_token(
            hostname,
            operator_token,
            service_accounts,
        )

    aggregated_briefs = []
    service_account_payloads = {}

    for service_account in service_accounts:
        np_name = service_account["np"]
        token_mgr = build_token_manager(hostname, creds, service_account)
        try:
            account_status = get_all_gateway_status(hostname, token_mgr.token, np_name)
        except requests.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else None
            if status_code != 503:
                raise
            log.error("%s gateway pull returned HTTP 503; continuing with ICS status", np_name)
            account_status = {"briefs": [], "retrievedCount": 0, "_gateway_pull_failed": True}
        service_account_payloads[np_name] = account_status

        for brief in account_status.get("briefs", []):
            if not isinstance(brief, dict):
                continue
            merged_brief = dict(brief)
            merged_brief["_np"] = np_name
            aggregated_briefs.append(merged_brief)

    aggregated_status = {
        "briefs": aggregated_briefs,
        "retrievedCount": len(aggregated_briefs),
        "serviceAccounts": [
            {
                "np": np_name,
                "retrievedCount": payload.get("retrievedCount", len(payload.get("briefs", []))),
            }
            for np_name, payload in service_account_payloads.items()
        ],
    }
    dump_gateway_status(aggregated_status)
    return aggregated_status, service_account_payloads


def build_token_manager(hostname: str, creds: dict, service_account: ServiceAccountConfig):
    if service_account["client_id"] and service_account["client_secret"]:
        return TokenManager(
            hostname,
            service_account["client_id"],
            service_account["client_secret"],
            service_account["np"],
        )

    raise ValueError(
        f"No credentials available for service account '{service_account['np']}'"
    )


def load_suspended_cache() -> set[str]:
    if not SUSPENDED_CACHE_PATH.is_file():
        return set()

    with SUSPENDED_CACHE_PATH.open(encoding="utf-8") as handle:
        return {line.strip().upper() for line in handle if line.strip()}


def append_suspended_cache(uuid: str) -> None:
    with SUSPENDED_CACHE_PATH.open("a", encoding="utf-8") as handle:
        handle.write(f"{uuid.upper()}\n")


def get_ics_status(api_token: str, uuid: str, count: int) -> str:
    cached_suspended = load_suspended_cache()
    normalized_uuid = uuid.upper()
    if normalized_uuid in cached_suspended:
        # ~ log.info("ICS cache hit: %s : suspended", normalized_uuid)
        log.info(f"ICS {count} cache hit: {normalized_uuid} : suspended")
        return "suspended"
    #if not uuid.startswith("647FDA-"):
    if True:
        url = f"https://ics.thingpark.com/manager/v1/gateways/{uuid}"
        resp = requests.get(url, headers={"X-Api-key": api_token, "Accept": "application/json"})
        resp.raise_for_status()
        payload = resp.json()
	    
        status = payload.get("status", {}).get("status")
        #print(f"{uuid} "+json.dumps(status,indent=2))
        if status is None:
            #raise ValueError("Unexpected ICS response: 'status.status' is missing")
            return "NotFound"
        if str(status).lower() == "suspended":
            append_suspended_cache(normalized_uuid)
        # ~ log.info("ICS: %s : %s", uuid, status)
    else:
       status="never"
    log.info(f"ICS {count} : {uuid} : {status}")
    return str(status)


def build_ics_status_index(api_token: str, uuids: list[str]) -> dict[str, str]:
    ics_status_index = {}
    cpt = 1
    for uuid in uuids:
        if uuid.upper().startswith("0016C0"):
            ics_status_index[uuid] = "NA"
            log.info("ICS %s skipped for %s : NA", cpt, uuid)
            cpt += 1
            continue
        try:
            ics_status_index[uuid] = get_ics_status(api_token, uuid, cpt)
        except requests.HTTPError as e:
            status_code = e.response.status_code if e.response is not None else None
            if status_code == 404:
                log.error("ICS %s : not found", uuid)
                ics_status_index[uuid] = "NotFound"
            elif status_code in {401, 403}:
                log.error("ICS %s : not authorized", uuid)
                ics_status_index[uuid] = "NotAuthorized"
            else:
                log.exception("ICS %s : HTTP error", uuid)
                ics_status_index[uuid] = "Error"
        except Exception:
            log.exception("ICS %s : unexpected error", uuid)
            ics_status_index[uuid] = "Error"
        cpt += 1
    return ics_status_index


def load_xlsx_paths_from_config(config_path: Path, creds: dict) -> list[Path]:
    service_accounts = normalize_service_accounts(creds)
    paths = []
    seen = set()

    for service_account in service_accounts:
        for configured_file in service_account["files"]:
            path = Path(configured_file)
            if not path.is_absolute():
                path = config_path.parent / path
            normalized_path = path.resolve()
            if normalized_path in seen:
                continue
            seen.add(normalized_path)
            paths.append(normalized_path)

    if not paths:
        raise ValueError(
            "No XLSX files configured. Add entries to 'credentials.service_accounts[].files'."
        )
    return paths


def find_column_index(header_row: tuple, column_name: str | tuple[str, ...]) -> int:
    names = (column_name,) if isinstance(column_name, str) else column_name
    for index, cell_value in enumerate(header_row):
        if isinstance(cell_value, str) and cell_value.strip() in names:
            return index
    raise ValueError(f"Column '{column_name}' not found")


def extract_uuids_from_workbook(path: Path) -> list[tuple[str, str]]:
    if not path.is_file():
        raise FileNotFoundError(f"XLSX file not found: {path}")

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet_name in workbook.sheetnames:
            worksheet = workbook[sheet_name]
            rows = worksheet.iter_rows(values_only=True)
            header_row = next(rows, None)
            if header_row is None:
                continue

            try:
                uuid_index = find_column_index(header_row, UUID_COLUMN_NAMES)
            except ValueError:
                continue
            try:
                eui_index = find_column_index(header_row, EUI_COLUMN_NAMES)
            except ValueError:
                eui_index = None

            gateways = []
            for row in rows:
                if uuid_index >= len(row):
                    continue
                cell_value = row[uuid_index]
                if cell_value is None:
                    continue
                uuid = str(cell_value).strip()
                if uuid:
                    eui = ""
                    if eui_index is not None and eui_index < len(row):
                        eui_value = row[eui_index]
                        if eui_value is not None:
                            eui = str(eui_value).strip()
                    gateways.append((uuid.upper(), eui))

            if not gateways:
                raise ValueError(f"No UUID values found in column '{UUID_COLUMN_NAME}' of {path}")

            return gateways
    finally:
        workbook.close()

    raise ValueError(f"Column '{UUID_COLUMN_NAME}' not found in any sheet of {path}")


def extract_uuid_groups(paths: list[Path]) -> list[tuple[Path, list[tuple[str, str]]]]:
    groups = []
    for path in paths:
        groups.append((path, extract_uuids_from_workbook(path)))
    total = sum(len(gateways) for _, gateways in groups)
    log.info("Total gateways from %d file(s): %d", len(groups), total)
    return groups


def resolve_service_account_for_path(path: Path, service_accounts: list[ServiceAccountConfig]) -> str:
    if len(service_accounts) == 1:
        return service_accounts[0]["np"]

    configured_matches = [
        service_account["np"]
        for service_account in service_accounts
        if any(path.name == Path(configured_file).name for configured_file in service_account["files"])
    ]
    if len(configured_matches) > 1:
        raise ValueError(
            f"XLSX file '{path.name}' is assigned to multiple service accounts: "
            f"{', '.join(configured_matches)}"
        )
    if configured_matches:
        return configured_matches[0]

    unbound_service_accounts = [
        service_account
        for service_account in service_accounts
        if not service_account["files"]
    ]
    if len(unbound_service_accounts) != len(service_accounts) and not unbound_service_accounts:
        raise ValueError(
            f"XLSX file '{path.name}' is not listed under any service account 'files' entry"
        )

    candidate_accounts = unbound_service_accounts or service_accounts
    path_name = path.stem.lower()
    matches = [
        service_account["np"]
        for service_account in candidate_accounts
        if service_account["np"].lower() in path_name
    ]
    if not matches:
        raise ValueError(
            f"Could not match XLSX file '{path.name}' to a configured service account 'np'"
        )

    matches.sort(key=len, reverse=True)
    best_match = matches[0]
    if len(matches) > 1 and len(matches[0]) == len(matches[1]):
        raise ValueError(
            f"XLSX file '{path.name}' matches multiple service accounts: {', '.join(matches)}"
        )
    return best_match


def bind_uuid_groups_to_service_accounts(
    uuid_groups: list[tuple[Path, list[tuple[str, str]]]],
    service_accounts: list[ServiceAccountConfig],
) -> list[tuple[Path, list[tuple[str, str]], str]]:
    return [
        (path, gateways, resolve_service_account_for_path(path, service_accounts))
        for path, gateways in uuid_groups
    ]


def select_service_accounts_for_uuid_groups(
    config_path: Path,
    creds: dict,
    uuid_groups: list[tuple[Path, list[tuple[str, str]]]],
) -> tuple[list[ServiceAccountConfig], list[tuple[Path, list[tuple[str, str]], str]]]:
    direct_service_accounts = normalize_service_accounts(creds)
    has_service_accounts = creds.get("service_accounts") is not None
    candidate_service_accounts = direct_service_accounts

    if not has_service_accounts:
        discovered_service_accounts = load_discovered_service_accounts(config_path)
        if len(discovered_service_accounts) > len(direct_service_accounts):
            candidate_service_accounts = discovered_service_accounts

    bound_uuid_groups = bind_uuid_groups_to_service_accounts(uuid_groups, candidate_service_accounts)
    required_nps = []
    for _, _, np_name in bound_uuid_groups:
        if np_name not in required_nps:
            required_nps.append(np_name)

    service_accounts_by_np = {service_account["np"]: service_account for service_account in candidate_service_accounts}
    selected_service_accounts = [service_accounts_by_np[np_name] for np_name in required_nps]
    return selected_service_accounts, bound_uuid_groups


def collect_unique_uuids(uuid_groups: list[tuple[Path, list[tuple[str, str]]]]) -> list[str]:
    seen = set()
    uuids = []
    for _, group_gateways in uuid_groups:
        for uuid, _ in group_gateways:
            if uuid not in seen:
                seen.add(uuid)
                uuids.append(uuid)
    if not uuids:
        raise ValueError("No UUIDs found in the provided XLSX files")
    return uuids


def build_status_index_by_account(all_status_by_account: dict[str, dict]) -> dict[str, dict[str, dict]]:
    status_index = {}
    for np_name, all_status in all_status_by_account.items():
        account_index = {}
        for brief in all_status.get("briefs", []):
            uuid = brief.get("lrrUUID")
            if uuid:
                account_index[str(uuid).upper()] = brief
        status_index[np_name] = account_index
    return status_index


def build_missing_gateway_status() -> dict:
    return {
        "state": "NotFound",
        "cnxState": "NotFound",
        "healthState": "NotFound",
        "upFrame": {"history": {"val": []}},
        "_missing_gateway": True,
    }


def get_cnx_class(cnx_state: str) -> str:
    classes = {
        "CNX": "sts-cnx",
        "DISC": "sts-disc",
        "NEVERCNX": "sts-nevercnx",
        "NOTFOUND": "sts-disc",
    }
    return classes.get(cnx_state.strip().upper(), "sts-unknown")


def get_ics_class(ics_status: str) -> str:
    normalized = ics_status.strip().lower()
    if normalized == "never":
        return "ics-never"
    if normalized == "notfound":
        return "ics-notfound"
    if "in_progress_" in normalized:
        return "ics-in-progress-image"
    if normalized == "suspended":
        return "ics-suspended"
    if normalized == "na":
        return "ics-na"
    return "ics-other"


def get_ics_label(ics_status: str) -> str:
    normalized = ics_status.strip()
    if "in_progress_" in normalized.lower():
        return normalized.rsplit("_", 1)[-1]
    return ics_status


def get_health_class(health_state: str) -> str:
    normalized = health_state.strip().upper()
    if normalized == "ACTIVE":
        return "sts-cnx"
    if normalized == "INIT":
        return "sts-nevercnx"
    if normalized == "NOTFOUND":
        return "sts-disc"
    if normalized in {"RF_ERROR", "BACKHAUL_CNX_ERROR"}:
        return "sts-disc"
    return "health-other"


def get_health_label(health_state: str) -> str:
    if health_state.strip().upper() == "BACKHAUL_CNX_ERROR":
        return "BACKHAUL"
    return health_state


def get_ul_total(status: dict) -> int:
    history_values = (((status.get("upFrame") or {}).get("history") or {}).get("val") or [])
    return sum(value for value in history_values if isinstance(value, (int, float)))


def load_uplinks_cache() -> dict[str, int]:
    if not UPLINKS_CACHE_PATH.is_file():
        return {}

    with UPLINKS_CACHE_PATH.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        uplinks = {}
        for row in reader:
            uuid = (row.get("UUID") or "").strip().upper()
            total_uplink = (row.get("totalUplink") or "").strip()
            if not uuid or not total_uplink:
                continue
            uplinks[uuid] = int(total_uplink)
        return uplinks


def write_uplinks_cache(uplinks: dict[str, int]) -> None:
    with UPLINKS_CACHE_PATH.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["UUID", "totalUplink"])
        for uuid in sorted(uplinks):
            writer.writerow([uuid, uplinks[uuid]])


def get_ul_total_markup(uuid: str, ul_total: int, previous_uplinks: dict[str, int]) -> str:
    previous_total = previous_uplinks.get(uuid)
    if previous_total is not None and ul_total > previous_total:
        return f'<span class="ul-inc">{ul_total}</span>'
    return str(ul_total)


def build_status_badge(label: str, css_class: str) -> str:
    short_label = label[:4]
    return (
        f'<div class="status-badge {css_class}">'
        f'<span class="status-badge-full">{html.escape(label)}</span>'
        f'<span class="status-badge-short">{html.escape(short_label)}</span>'
        "</div>"
    )


def build_section_id(label: str, used_ids: set[str]) -> str:
    section_id = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "batch"
    candidate = f"batch-{section_id}"
    suffix = 2
    while candidate in used_ids:
        candidate = f"batch-{section_id}-{suffix}"
        suffix += 1
    used_ids.add(candidate)
    return candidate


def build_html_report(
    uuid_groups: list[tuple[Path, list[tuple[str, str]], str]],
    status_index: dict[str, dict[str, dict]],
    ics_status_index: dict[str, str],
    previous_uplinks: dict[str, int],
) -> tuple[str, int, int, int, dict[str, dict[str, int]]]:
    sections = []
    summary_rows = []
    used_section_ids = set()
    total_gateway_count = 0
    total_connected_count = 0
    total_suspended_count = 0
    prefix_counts = initialize_prefix_counts()
    non_suspended_by_prefix = {prefix: [] for prefix in PREFIXES}

    for path, gateways, service_account_name in sorted(
        uuid_groups,
        key=lambda group: (group[0].stem.casefold(), group[0].name.casefold()),
    ):
        section_title = path.stem
        section_id = build_section_id(section_title, used_section_ids)
        account_status_index = status_index[service_account_name]
        rows = []
        cnx_count = 0
        disc_count = 0
        nevercnx_count = 0
        notfound_count = 0
        never_count = 0
        suspended_count = 0
        for uuid, eui in gateways:
            status = account_status_index[uuid]
            cnx_state = str(status["cnxState"])
            health_state = str(status["healthState"])
            health_label = get_health_label(health_state)
            ul_total = get_ul_total(status)
            ul_total_markup = get_ul_total_markup(uuid, ul_total, previous_uplinks)
            ics_status = ics_status_index[uuid]
            ics_label = get_ics_label(ics_status)
            cnx_class = get_cnx_class(cnx_state)
            ics_class = get_ics_class(ics_status)
            health_class = get_health_class(health_state)
            if cnx_state == "CNX":
                cnx_count += 1
            elif cnx_state == "DISC":
                disc_count += 1
            elif cnx_state == "NEVERCNX":
                nevercnx_count += 1
            elif cnx_state == "NotFound":
                notfound_count += 1
            normalized_ics_status = ics_status.strip().lower()
            if normalized_ics_status == "never":
                never_count += 1
            if normalized_ics_status == "suspended":
                suspended_count += 1
            for prefix, counts in prefix_counts.items():
                if uuid.startswith(prefix):
                    counts["total"] += 1
                    if normalized_ics_status == "suspended":
                        counts["suspended"] += 1
                    else:
                        non_suspended_by_prefix[prefix].append((section_title, eui, uuid, ics_label, ics_class))
                    break
            rows.append(
                "        <tr>\n"
                f"          <td>{html.escape(eui)}</td>\n"
                f"          <td>{html.escape(uuid)}</td>\n"
                f"          <td>{build_status_badge(ics_label, ics_class)}</td>\n"
                f"          <td>{build_status_badge(cnx_state, cnx_class)}</td>\n"
                f"          <td>{build_status_badge(health_label, health_class)}</td>\n"
                f"          <td>{ul_total_markup}</td>\n"
                "        </tr>"
            )

        summary_text = (
            f"Total: {len(gateways)} Cnx: {cnx_count} Disc: {disc_count} "
            f"Nevercnx: {nevercnx_count} NotFound: {notfound_count} "
            f"Never: {never_count} Suspended: {suspended_count}"
        )
        total_gateway_count += len(gateways)
        total_connected_count += cnx_count
        total_suspended_count += suspended_count
        summary_class = "section-summary section-summary-all-suspended" if gateways and len(gateways) == suspended_count else "section-summary"
        summary_row_classes = ["summary-row-link"]
        if notfound_count:
            summary_row_classes.append("summary-has-notfound")
        elif gateways and len(gateways) == suspended_count:
            summary_row_classes.append("summary-all-suspended")
        elif gateways and cnx_count == len(gateways) and never_count == 0:
            summary_row_classes.append("summary-all-cnx-never-ok")
        summary_row_attrs = (
            f' class="{" ".join(summary_row_classes)}"'
            f' onclick="location.href=\'#{section_id}\'"'
            f' onkeydown="if (event.key === \'Enter\' || event.key === \' \') {{ event.preventDefault(); location.href=\'#{section_id}\'; }}"'
            ' tabindex="0"'
            ' role="link"'
        )
        summary_rows.append(
            f"        <tr{summary_row_attrs}>\n"
            + f'          <td><a href="#{section_id}">{html.escape(section_title)}</a></td>\n'
            + f"          <td>{len(gateways)}</td>\n"
            + f"          <td>{cnx_count}</td>\n"
            + f"          <td>{disc_count}</td>\n"
            + f"          <td>{nevercnx_count}</td>\n"
            + f"          <td>{notfound_count}</td>\n"
            + (
                f'          <td class="summary-never-alert">{never_count}</td>\n'
                if never_count
                else f'          <td class="summary-never-ok">{never_count}</td>\n'
            )
            + f"          <td>{suspended_count}</td>\n"
            + "        </tr>"
        )
        #            f"    <p>Service account: {html.escape(service_account_name)}</p>\n"
        sections.append(
            f'    <h2 id="{section_id}"><a href="#summary" title="Back to summary">{html.escape(section_title)} ↥</a></h2>\n'
            f"    <p class=\"{summary_class}\">{summary_text}</p>\n"
            "    <table class=\"batch-table prefix-status-table\">\n"
            "      <colgroup>\n"
            "        <col class=\"col-eui\">\n"
            "        <col class=\"col-lrr-uuid\">\n"
            "        <col class=\"col-ics-state\">\n"
            "        <col class=\"col-cnx-state\">\n"
            "        <col class=\"col-health-state\">\n"
            "        <col class=\"col-ul-total\">\n"
            "      </colgroup>\n"
            "      <thead>\n"
            "        <tr>\n"
            "          <th>EUI</th>\n"
            "          <th>LRR-UUID</th>\n"
            "          <th>ICS Status</th>\n"
            "          <th>Connection State</th>\n"
            "          <th>Health State</th>\n"
            "          <th>Last hour UL</th>\n"
            "        </tr>\n"
            "      </thead>\n"
            "      <tbody>\n"
            f"{chr(10).join(rows)}\n"
            "      </tbody>\n"
            "    </table>"
        )
        #f"    <p>Service account: {html.escape(service_account_name)}</p>\n"

    # ~ generated_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    generated_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:00 %Z")
    summary_html = ""
    if summary_rows:
        overall_summary = (
            f"    <p class=\"section-summary\">Suspended total: "
            f"{total_suspended_count}/{total_gateway_count} "
            f"({format_percentage(total_suspended_count, total_gateway_count)})</p>"
        )
        prefix_summary = "\n".join(
            (
                f"    <p class=\"section-summary\">Suspended {prefix}: "
                f"{counts['suspended']}/{counts['total']} "
                f"({format_percentage(counts['suspended'], counts['total'])})</p>"
            )
            for prefix, counts in prefix_counts.items()
        )
        summary_html = (
            f'    <h2 id="summary">Summary</h2>\n'
            "    <table class=\"summary-table\">\n"
            "      <thead>\n"
            "        <tr>\n"
            "          <th>Batch</th>\n"
            "          <th>Total</th>\n"
            "          <th>Cnx</th>\n"
            "          <th>Disc</th>\n"
            "          <th>Nevercnx</th>\n"
            "          <th>NotFound</th>\n"
            "          <th>Never</th>\n"
            "          <th>Suspended</th>\n"
            "        </tr>\n"
            "      </thead>\n"
            "      <tbody>\n"
            f"{chr(10).join(summary_rows)}\n"
            "      </tbody>\n"
            "    </table>\n"
            "    <p class=\"section-summary\"><a href=\"#non-suspended-by-prefix\">Non-suspended by prefix</a></p>\n"
            f"{overall_summary}\n"
            f"{prefix_summary}\n"
            f"    <hr>\n"
        )
    prefix_status_sections = []
    for prefix, gateways in non_suspended_by_prefix.items():
        if prefix == "0016C0":
            continue
        prefix_rows = "\n".join(
            (
                "        <tr>\n"
                f"          <td>{html.escape(section_title)}</td>\n"
                f"          <td>{html.escape(eui)}</td>\n"
                f"          <td>{html.escape(uuid)}</td>\n"
                f"          <td>{build_status_badge(ics_label, ics_class)}</td>\n"
                "        </tr>"
            )
            for section_title, eui, uuid, ics_label, ics_class in gateways
        )
        prefix_status_sections.append(
            f"    <h2>Non-suspended {prefix}</h2>\n"
            f"    <p class=\"section-summary\">Count: {len(gateways)}</p>\n"
            "    <table class=\"batch-table prefix-status-table\">\n"
            "      <colgroup>\n"
            "        <col>\n"
            "        <col class=\"col-eui\">\n"
            "        <col class=\"col-lrr-uuid\">\n"
            "        <col class=\"col-ics-state\">\n"
            "      </colgroup>\n"
            "      <thead>\n"
            "        <tr>\n"
            "          <th>Batch</th>\n"
            "          <th>EUI</th>\n"
            "          <th>LRR-UUID</th>\n"
            "          <th>ICS Status</th>\n"
            "        </tr>\n"
            "      </thead>\n"
            "      <tbody>\n"
            f"{prefix_rows}\n"
            "      </tbody>\n"
            "    </table>"
        )
    prefix_status_html = ""
    if prefix_status_sections:
        prefix_status_html = (
            "    <hr>\n"
            "    <h2 id=\"non-suspended-by-prefix\"><a href=\"#summary\">Non-suspended by prefix ↥</a></h2>\n"
            f"{chr(10).join(prefix_status_sections)}\n"
        )
    return (
        f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Gateway Status</title>
    <link rel="stylesheet" href="{html.escape(CSS_DUMP_PATH.name)}">
  </head>
  <body>
    <h1>Gateway Status</h1>
    <div>
      <p id="timestamp">Generated: {html.escape(generated_at)}</p>
    </div>
{summary_html}
{chr(10).join(sections)}
{prefix_status_html}
  </body>
</html>
""",
        total_suspended_count,
        total_gateway_count,
        total_connected_count,
        prefix_counts,
    )


def write_html_report(report_html: str) -> None:
    with HTML_DUMP_PATH.open("w", encoding="utf-8") as handle:
        handle.write(report_html)


def build_current_uplinks(
    status_index: dict[str, dict[str, dict]],
    uuid_groups: list[tuple[Path, list[tuple[str, str]], str]],
) -> dict[str, int]:
    uplinks = {}
    for _, gateways, service_account_name in uuid_groups:
        account_status_index = status_index.get(service_account_name, {})
        for uuid, _ in gateways:
            status = account_status_index.get(uuid)
            if status is None or status.get("_missing_gateway"):
                continue
            uplinks[uuid] = get_ul_total(status)
    return uplinks


def main() -> tuple[int, int, int, dict[str, dict[str, int]]]:
    parser = argparse.ArgumentParser(description="Check ThingPark gateway status via the bulk gateway list.")
    parser.add_argument("-c", "--config", required=True, help="Path to JSON config file")
    args = parser.parse_args()

    log.info("--------------------------------------------------------")
    config = load_config(args.config)
    creds = config["credentials"]
    config_path = Path(args.config)
    xlsx_paths = load_xlsx_paths_from_config(config_path, creds)
    uuid_groups = extract_uuid_groups(xlsx_paths)
    service_accounts, bound_uuid_groups = select_service_accounts_for_uuid_groups(
        config_path,
        creds,
        uuid_groups,
    )
    requested_uuids = collect_unique_uuids(uuid_groups)

    _, all_status_by_account = get_all_gateway_statuses(
        creds["platform_hostname"],
        creds,
        service_accounts,
    )
    status_index = build_status_index_by_account(all_status_by_account)
    ics_status_index = build_ics_status_index(creds["ics_token"], requested_uuids)
    previous_uplinks = load_uplinks_cache()

    for _, gateways, service_account_name in bound_uuid_groups:
        account_status_index = status_index.setdefault(service_account_name, {})
        for uuid, _ in gateways:
            if uuid in account_status_index:
                continue
            log.error("Gateway %s : not found in service account %s", uuid, service_account_name)
            account_status_index[uuid] = build_missing_gateway_status()

    report_html, total_suspended_count, total_gateway_count, total_connected_count, prefix_counts = build_html_report(
        bound_uuid_groups,
        status_index,
        ics_status_index,
        previous_uplinks,
    )
    write_html_report(report_html)
    write_uplinks_cache(build_current_uplinks(status_index, bound_uuid_groups))

    for _, gateways, service_account_name in bound_uuid_groups:
        account_status_index = status_index[service_account_name]
        for uuid, _ in gateways:
            status = account_status_index[uuid]
            log.info("%s (%s) : %s %s", uuid, service_account_name, status["state"], status["cnxState"])

    return total_suspended_count, total_gateway_count, total_connected_count, prefix_counts


if __name__ == "__main__":
    started_at = time.monotonic()
    try:
        total_suspended_count, total_gateway_count, total_connected_count, prefix_counts = main()
        log.info(
            "Connected: %s/%s (%s)",
            total_connected_count,
            total_gateway_count,
            format_percentage(total_connected_count, total_gateway_count),
        )
        log.info(
            "Suspended total: %s/%s (%s)",
            total_suspended_count,
            total_gateway_count,
            format_percentage(total_suspended_count, total_gateway_count),
        )
        for prefix, counts in prefix_counts.items():
            log.info(
                "Suspended %s: %s/%s (%s)",
                prefix,
                counts["suspended"],
                counts["total"],
                format_percentage(counts["suspended"], counts["total"]),
            )
        log.info("DONE (%s)", format_duration(time.monotonic() - started_at))
    except requests.HTTPError as e:
        log.exception("HTTP error: %s %s", e.response.status_code, e.response.text)
        sys.exit(1)
    except Exception as e:
        log.exception("Error: %s", e)
        sys.exit(1)
