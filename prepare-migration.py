#!/usr/bin/env python3
"""Prepare TPE import files from a service-account config and a gateway CSV.

Outputs:
  <prefix>-tpe-import.json
  <prefix>-tpe-import-gw.csv
"""
import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path


def load_config(path):
    text = Path(path).read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # tolerate missing commas between top-level members ("}" newline "\"key\"")
        fixed = re.sub(r'([}\]"\d])(\s*\n\s*")', r"\1,\2", text)
        try:
            return json.loads(fixed)
        except json.JSONDecodeError as e:
            sys.exit(f"error: cannot parse {path}: {e}")


GW_HEADER = ["uuid", "model", "name", "lat", "lon", "altitude", "rfregion"]
# column positions in the BS importation CSV (';' separated)
COL = {"uuid": 1, "model": 5, "name": 6, "rfregion": 22, "lat": 25, "lon": 26, "altitude": 27}


def convert(infile, outfile, coords=None):
    n = 0
    coords = coords or {}
    with open(infile, newline="", encoding="utf-8-sig") as fin, \
            open(outfile, "w", newline="", encoding="utf-8") as fout:
        w = csv.writer(fout, lineterminator="\n")
        w.writerow(GW_HEADER)
        for row in csv.reader(fin, delimiter=";"):
            if not row or not row[0].strip() or row[0].lstrip().startswith("#"):
                continue
            if row[0].strip() != "CREATE_BS":
                continue
            get = lambda k: row[COL[k]].strip() if len(row) > COL[k] else ""
            rec = {k: get(k) for k in GW_HEADER}
            extra = coords.get(rec["uuid"].upper(), {})
            for k in ("lat", "lon", "rfregion"):
                rec[k] = rec[k] or extra.get(k, "")
            rec["altitude"] = rec["altitude"] or extra.get("altitude", "") or "0"
            w.writerow([rec[k] for k in GW_HEADER])
            n += 1
    return n


ICS_HOST = "ics.thingpark.com"
AGENT_HEADER = ["EUI", "LRR-UUID", "Owner-Key", "curl_command", "lwp_id", "LRRID", "new_password"]
CURL_TMPL = ("curl -s -X GET 'https://{host}/auth/v1/gateways/{uuid}/agent?key={key}' "
             "-o /tmp/agent && sh /tmp/agent")


def read_table(path):
    if Path(path).suffix.lower() in (".xlsx", ".xlsm", ".xls"):
        import openpyxl
        ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    else:
        with open(path, newline="", encoding="utf-8-sig") as f:
            first = f.readline()
            f.seek(0)
            delim = ";" if first.count(";") > first.count(",") else ","
            rows = list(csv.reader(f, delimiter=delim))
    return [str(c or "").strip().lower() for c in rows[0]], rows[1:]


def load_macs(path):
    """Return {key (uppercase): (MAC, GTW EUI)}; MAC is the 'MAC' / 'MAC EUI (Everynet)' value of the row,
    key is that MAC, the row's 'GTW EUI' or its 'LRR-UUID'."""
    header, rows = read_table(path)
    mac_i = next((header.index(n) for n in ("mac", "mac eui (everynet)") if n in header), None)
    if mac_i is None:
        sys.exit(f"error: no 'MAC' or 'MAC EUI (Everynet)' column in {path}")
    gtw_i = header.index("gtw eui") if "gtw eui" in header else None
    uuid_i = header.index("lrr-uuid") if "lrr-uuid" in header else None
    cell = lambda r, i: "" if i is None or len(r) <= i or r[i] is None else str(r[i]).strip().upper()
    out = {}
    for r in rows:
        mac, gtw = cell(r, mac_i), cell(r, gtw_i)
        if not mac and not gtw:
            continue
        for k in (mac, gtw, cell(r, uuid_i)):
            if k:
                out[k] = (mac, gtw)
    return out


def load_coords(path):
    """Return {LRR-UUID (uppercase): {lat, lon, altitude, rfregion}} from the 'LRR-UUID', 'Lat', 'Lon',
    'Altitude'/'Alt' and 'RF-Region-ID' columns."""
    header, rows = read_table(path)
    if "lrr-uuid" not in header:
        return {}
    cols = {"lat": ("lat",), "lon": ("lon",), "altitude": ("altitude", "alt"), "rfregion": ("rf-region-id",)}
    idx = {k: next((header.index(n) for n in names if n in header), None) for k, names in cols.items()}
    iu = header.index("lrr-uuid")
    cell = lambda r, i: "" if i is None or len(r) <= i or r[i] is None else str(r[i]).strip()
    return {str(r[iu]).strip().upper(): {k: cell(r, i) for k, i in idx.items()}
            for r in rows if len(r) > iu and r[iu]}


def build_agent_csv(infile, outfile, macs):
    n = missing = 0
    with open(infile, newline="", encoding="utf-8-sig") as fin, \
            open(outfile, "w", newline="", encoding="utf-8") as fout:
        w = csv.writer(fout, lineterminator="\n")
        w.writerow(AGENT_HEADER)
        for row in csv.reader(fin, delimiter=";"):
            if len(row) < 3 or row[0].strip() != "CREATE_BS":
                continue
            uuid, key = row[COL["uuid"]].strip(), row[2].strip()
            m = re.search(r"EUI\s+([0-9A-Fa-f]{16})", row[3] if len(row) > 3 else "")
            mac, gtw = macs.get(uuid.upper()) or (macs.get(m.group(1).upper(), ("", "")) if m else ("", ""))
            # 0016C0- (Everynet) gateways use the MAC, all others the GTW EUI (MAC when it is empty)
            eui = mac if uuid.upper().startswith("0016C0-") else gtw or mac
            if not eui:
                missing += 1
                print(f"warning: no EUI match in --eui file for {row[COL['name']].strip() or uuid}",
                      file=sys.stderr)
            w.writerow([eui, uuid, key, CURL_TMPL.format(host=ICS_HOST, uuid=uuid, key=key), "", "", ""])
            n += 1
    return n, missing


def csv_to_xlsx(csv_path, xlsx_path):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    with open(csv_path, newline="", encoding="utf-8") as f:
        for row in csv.reader(f):
            ws.append(row)
    wb.save(xlsx_path)


def add_status_files(status_path, partner_id, filename):
    """Register filename under credentials.service_accounts of the status config."""
    status = load_config(status_path)
    accounts = status.setdefault("credentials", {}).setdefault("service_accounts", [])
    if partner_id.startswith("sup:"):
        key, value = "np", partner_id[len("sup:"):]
    else:
        key, value = "sub", partner_id
    if any(filename in a.get("files", []) for a in accounts):
        return
    entry = next((a for a in accounts if a.get(key) == value), None)
    if entry is None:
        entry = {key: value, "files": []}
        accounts.append(entry)
    entry.setdefault("files", []).append(filename)
    Path(status_path).write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")


def local_copy(files, monitor_dir):
    """Copy files into the monitor subdir (used instead of scp with --local)."""
    monitor_dir.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copyfile(f, monitor_dir / Path(f).name)
        print(f"copied {f} -> {monitor_dir}")


def scp_status(status_path, outdir, dest, local=False):
    """scp the status config and every file listed in service_accounts to status_destination."""
    status = load_config(status_path)
    if not dest and not local:
        print("warning: no status_destination in --config file, skipping scp", file=sys.stderr)
        return
    files = [str(status_path)]
    for acc in status.get("credentials", {}).get("service_accounts", []):
        for name in acc.get("files", []):
            f = Path(outdir) / name
            if not f.is_file():
                sys.exit(f"error: listed file not found: {f}")
            if str(f) not in files:
                files.append(str(f))
    if local:
        return local_copy(files, Path(outdir) / "monitor")
    try:
        target = f"{dest['user']}@{dest['hostname']}:{dest['path']}"
    except KeyError as e:
        sys.exit(f"error: status_destination is missing {e}")
    cmd = ["scp", *files, target]
    print("running:", " ".join(cmd))
    if subprocess.run(cmd).returncode != 0:
        sys.exit("error: scp failed")


def write_precommission(infile, outfile):
    with open(infile, newline="", encoding="utf-8-sig") as fin, \
            open(outfile, "w", encoding="utf-8") as fout:
        for row in csv.reader(fin, delimiter=";"):
            if len(row) > COL["uuid"] and row[0].strip() == "CREATE_BS":
                uuid = row[COL["uuid"]].strip().upper()
                if not uuid.startswith("0016C0"):
                    fout.write(uuid + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--config", "-c", required=True, help="service account json (platform-sa.json)")
    p.add_argument("--infile", "-i", required=True, help="input gateway CSV")
    p.add_argument("--prefix", required=True, help="output file prefix")
    p.add_argument("--status", "-s", help="status page configuration json (e.g. sa.json), copied to outdir (same filename); with --eui the xlsx is added to credentials.service_accounts")
    p.add_argument("--eui", help="CSV/XLSX file with a MAC or 'MAC EUI (Everynet)' column, optionally 'GTW EUI' and 'LRR-UUID' (e.g. GTWs_CE.xlsx); creates <prefix>-<infile>.csv and .xlsx; its Lat/Lon/Altitude/RF-Region-ID (matched on LRR-UUID) fill empty values in the tpe-import-gw csv; altitude defaults to 0")
    p.add_argument("--local", "--no-scp", dest="local", action="store_true", help="do not scp; copy the files that would be scp'd to <outdir>/monitor instead")
    p.add_argument("--outdir", "-o", default=".", help="output directory (default: .)")
    args = p.parse_args()

    cfg = load_config(args.config)
    try:
        credentials = cfg["credentials"]
        partner_id = cfg["settings"]["partner_id"]
    except KeyError as e:
        sys.exit(f"error: missing {e} in {args.config}")

    if not Path(args.infile).is_file():
        sys.exit(f"error: input file not found: {args.infile}")

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    csv_base = f"{args.prefix}-tpe-import-gw"
    json_out = outdir / f"{args.prefix}-tpe-import.json"
    csv_out = outdir / f"{csv_base}.csv"

    out = {
        "credentials": credentials,
        "settings": {"csv_file": csv_base, "partner_id": partner_id},
    }
    json_out.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    if args.eui and not Path(args.eui).is_file():
        sys.exit(f"error: eui file not found: {args.eui}")
    n = convert(args.infile, csv_out, load_coords(args.eui) if args.eui else None)
    precom_out = outdir / f"{args.prefix}-ics-precommission.csv"
    write_precommission(args.infile, precom_out)
    print(f"wrote {json_out}\nwrote {csv_out} ({n} gateways)\nwrote {precom_out}")

    if args.status:
        if not Path(args.status).is_file():
            sys.exit(f"error: status file not found: {args.status}")
        dst = outdir / Path(args.status).name
        if dst.resolve() != Path(args.status).resolve():
            shutil.copyfile(args.status, dst)
        print(f"wrote {dst}")

    if args.eui:
        if not Path(args.eui).is_file():
            sys.exit(f"error: eui file not found: {args.eui}")
        agent_out = outdir / f"{args.prefix}-{Path(args.infile).name}"
        total, missing = build_agent_csv(args.infile, agent_out, load_macs(args.eui))
        print(f"wrote {agent_out} ({total} rows, {missing} without EUI)")
        xlsx_out = agent_out.with_suffix(".xlsx")
        csv_to_xlsx(agent_out, xlsx_out)
        print(f"wrote {xlsx_out}")
        if args.status:
            add_status_files(dst, partner_id, xlsx_out.name)
            print(f"updated {dst}")
            scp_status(dst, outdir, cfg.get("status_destination"), args.local)

    scp_migration(sorted(outdir.glob(f"{args.prefix}-*.csv")), cfg.get("migration_destination"), args.local, outdir)


def scp_migration(files, dest, local=False, outdir=Path(".")):
    """scp the generated CSV files to migration_destination."""
    if local:
        return local_copy(files, Path(outdir) / "monitor")
    if not dest:
        print("warning: no migration_destination in --config file, skipping scp", file=sys.stderr)
        return
    try:
        target = f"{dest['user']}@{dest['hostname']}:{dest['path']}"
    except KeyError as e:
        sys.exit(f"error: migration_destination is missing {e}")
    cmd = ["scp", *map(str, files), target]
    print("running:", " ".join(cmd))
    if subprocess.run(cmd).returncode != 0:
        sys.exit("error: scp failed")


if __name__ == "__main__":
    main()
