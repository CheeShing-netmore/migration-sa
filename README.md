- create a service account per NP/SUB beforehand


# Usage

```
python3 ./prepare-migration.py -c platform-sa-netmore-sa-public-network.json -i first_batch-sample.csv --prefix test --eui GTWs_CE.xlsx --status sa.json
```

- platform-sa-netmore-sa-public-network.json:

```
{
  "credentials": {
    "platform_hostname": "thingparkenterprise.sa.actility.com",
    "client_id": "sup-netmore-sa-public-network/yanik",
    "client_secret": "RfNxH01OcxDYcyKySQAMHL9z2k6DPb9W"
  },
  "status_destination": {
	"hostname": "shuttle.home",
	"user": "ycawidro",
	"path": "~/dev/migration-sa/"
  },
  "settings": {
    "partner_id": "sup:netmore-sa-public-network"
  }
}
```

- sa.json:

```
{
  "credentials": {
    "platform_hostname": "thingparkenterprise.sa.actility.com",
    "ics_token": "jyCCYwKUq0L5bbDIGbirSSMDNg_o2daTJmhm-P2FqF8",
    "ope_said": "ope-actility-tpe-ope/yanik",
    "ope_sasecret": "agLjR8T82FysFeYcCViZqqTgXiAWUNlr",
    "service_accounts": [
    ]
  }
}

```

- GTWs_CE.xlsx or GTWs_CE.csv:
```
MAC	Model	Sitename	Configuration	Lat	Lon	Operator	ICCID	APN
a8c2462cd8d70000	[Browan] WAPS-232N_LW	Netmore (FOR001ZS)	LRR	-3.8142139	-38.491588	Allcom (T-5GB)	89555480000077416754	allcom.br
```

# Output log sample

```
$ python3 ./prepare-migration.py -c platform-sa-netmore-sa-public-network.json -i first_batch-sample.csv --prefix test --eui GTWs_CE.xlsx --status sa.json
wrote test-tpe-import.json
wrote test-tpe-import-gw.csv (5 gateways)
wrote sa.json
wrote test-first_batch-sample.csv (5 rows, 0 without EUI)
wrote test-first_batch-sample.xlsx
updated sa.json
running: scp sa.json test-first_batch-sample.xlsx ycawidro@shuttle.home:~/dev/migration-sa/
sa.json                                                                                        100%  418   137.7KB/s   00:00    
test-first_batch-sample.xlsx                                                                   100% 5186     1.8MB/s   00:00   
```


# TPE import

test-tpe-import.json and test-tpe-import-gw.csv to be used:

- Check credentials:

```
python3 gateway-import.py -c test-tpe-import.json --dryrun
```

- Then execute:

```
python3 gateway-import.py -c test-tpe-import.json
```

# ICS pre-commission
- Use test-ics-precommission.csv for precomissioning on ICS
- Get the owner-key and change the value in first_batch-sample.csv

```
./change-owner-key.py -i first_batch-sample.csv --owner ABCDEF
```

# ICS import

Rerun to update the owner key in the batch files

```
python3 ./prepare-migration.py -c platform-sa-netmore-sa-public-network.json -i first_batch-sample.csv --prefix test --eui GTWs_CE.xlsx --status sa.json
```

then
```
python3 ./prepare-migration.py -c platform-sa-netmore-sa-public-network.json -i first_batch-sample.csv --prefix test --eui GTWs_CE.xlsx --status sa.json
```

Import: **first_batch-sample.csv**


# Tools

Both tools accept a comma separated list of UUID
## ICS check log

With **sa.json** ics_token:
```
{
  "credentials": {
    "platform_hostname": "thingparkenterprise.sa.actility.com",
    "ics_token": "xxxxxxxxxxxxxxxxx",
    "ope_said": "ope-actility-tpe-ope/yanik",
    "ope_sasecret": "XXXXXXXXXXXXXXXXXXXXXXXXXXXXX",
    "service_accounts": [
      {
         "np": "netmore-sa-public-network"
      }
    ]
  }
}
```


```
./gateway-ics-log.py -c sa.json -u 1C497B-A8C246399314
```

## Force certificate renew

With **sa.json** operator service account:
```
{
  "credentials": {
    "platform_hostname": "thingparkenterprise.sa.actility.com",
    "ics_token": "xxxxxxxxxxxxxxxxx",
    "ope_said": "ope-actility-tpe-ope/yanik",
    "ope_sasecret": "XXXXXXXXXXXXXXXXXXXXXXXXXXXXX",
    "service_accounts": [
      {
         "np": "netmore-sa-public-network"
      }
    ]
  }
}
```

```
./gateway-cert-renew.py -c sa.json --uuid 7076FF-7076FF0346E5 --dryrun
./gateway-cert-renew.py -c sa.json --uuid 7076FF-7076FF0346E5 
```

# RAT Issue
- Tektelic
```
curl -s https://docs.netmoregroup.com/downloads/rat/netmore-rat-installer.sh -o /tmp/nrat.sh && sh /tmp/nrat.sh
tail -f /var/volatile/log/rat-watch.log
grep enabled /opt/rat/etc/configuration.sh
sed -i 's/ssh_enabled="no"/ssh_enabled="yes"/g' /opt/rat/etc/configuration.sh && /etc/init.d/rat-monitor restart
sed -i 's/ssh_enabled="no"/ssh_enabled="yes"/g;s/openvpn_enabled="no"/openvpn_enabled="yes"/g' /opt/rat/etc/configuration.sh && grep enabled /opt/rat/etc/configuration.sh && /etc/init.d/rat-monitor restart
sed -i 's/ssh_enabled="no"/ssh_enabled="yes"/g;s/openvpn_enabled="no"/openvpn_enabled="yes"/g' /opt/rat/etc/configuration.sh && grep enabled /opt/rat/etc/configuration.sh && /etc/init.d/rat-monitor stop
/etc/init.d/rat-monitor restart
/etc/init.d/rat-monitor stop
```

- Kerlink
```
curl -s https://docs.netmoregroup.com/downloads/rat/netmore-rat-installer.sh -o /tmp/nrat.sh && sh /tmp/nrat.sh
grep enabled /user/rat/etc/configuration.sh
sed -i 's/ssh_enabled="no"/ssh_enabled="yes"/g' /user/rat/etc/configuration.sh && grep enabled /user/rat/etc/configuration.sh && /etc/init.d/rat-monitor restart
sed -i 's/ssh_enabled="no"/ssh_enabled="yes"/g' /user/rat/etc/configuration.sh && grep enabled /user/rat/etc/configuration.sh && /etc/init.d/rat-monitor stop
tail -f /var/log/rat-watch.log
/etc/init.d/rat-monitor restart
```
- Cloudcell
```
mount -o rw,remount /;rm /var/log/ranproxy_fwd*log -vf
curl -s https://docs.netmoregroup.com/downloads/rat/netmore-rat-installer.sh -o /tmp/nrat.sh && sh /tmp/nrat.sh
grep enabled /app/rat/etc/configuration.sh
sed -i 's/ssh_enabled="no"/ssh_enabled="yes"/g' /user/rat/etc/configuration.sh && grep enabled /app/rat/etc/configuration.sh && sv restart rat
sed -i 's/ssh_enabled="no"/ssh_enabled="yes"/g' /user/rat/etc/configuration.sh && grep enabled /app/rat/etc/configuration.sh && sv stop rat
sv restart rat & tail -f /var/log/rat-watch.log
tail -f /var/log/rat-watch.log
sv restart rat
```

- Multitech
```
curl -s https://docs.netmoregroup.com/downloads/rat/netmore-rat-installer.sh -o /tmp/nrat.sh && sh /tmp/nrat.sh
grep enabled /opt/rat/etc/configuration.sh
tail -f /var/log/rat-watch.log
/etc/init.d/rat-monitor restart
```
# Execution time samples
- 7 Connected cloudcell
  - 1m32.655s for gateways.yaml --tags ram,rat,gather
- 4 Connected cloudcell:
  - 1m19.438s for migration.yaml -e migrate=true --limit B0FD0B7004750000,B0FD0B7004060000,B0FD0B7007070000,B0FD0B70035E0000

# Migration

## Transform from Everynet XLSX to ICS template import

```
$ ./everynet-input-to-ics-template.py -i file.xlsx
wrote file.ics.csv (7 gateways)
```

## Prepare

```
$ python3 ./prepare-migration.py -c platform-sa-netmore-sa-public-network.json -i file.ics.csv --prefix cloudcell-2026-12-04 --eui file.xlsx --status sa.json
wrote cloudcell-2026-12-04-tpe-import.json
wrote cloudcell-2026-12-04-tpe-import-gw.csv (7 gateways)
wrote cloudcell-2026-12-04-ics-precommission.csv
wrote sa.json
wrote cloudcell-2026-12-04-file.ics.csv (7 rows, 0 without EUI)
wrote cloudcell-2026-12-04-file.ics.xlsx
updated sa.json
...
```

## Create inventory

```
python3 files/gen_inventory.py -i test-first_batch-sample.csv --platform sa
$ python3 files/gen_inventory.py -i cloudcell-2026-12-04-file.ics.csv --platform sa
Wrote 7 hosts to PWD/cloudcell-2026-12-04-file.ics.ini
```

## Test and Gather data
- By default:
  - #1: checks if EUI exists in RAM
  - #2: checks if gateway-login.sh (or gwl) works
  - #3: perform gather to pull MAC, apn, version ...
```
ansible-playbook -i hosts/test-first_batch-sample.ini gateways.yaml --tags ram,rat,gather
```

## Migration Dryrun

```
ansible-playbook -i hosts/test-first_batch-sample.ini migration.yaml
```

## Real Migration

### LRR
```
ansible-playbook -i hosts/test-first_batch-sample.ini migration.yaml -e migrate=true
```

### Cloudcell

bs.sh
```
#!/bin/bash
FILESHOST="https://ks5.kawi.fr/sa/cloudgw"
sv stop lora
mount -o rw,remount /
mv /app/lora/ranproxy /app/lora/ranproxy_backup
mv /app/lora/run /app/lora/run_backup

sv stop ranmon
touch /etc/runit/service/ranmon/down
sv stop ranmon

wget $FILESHOST/station -O /app/lora/station
wget $FILESHOST/cloudcell_lora_run  -O /app/lora/run
chmod 755 /app/lora/station
chmod 755 /app/lora/run
mkdir -p /configs/station
curl $FILESHOST/cups.trust > /configs/station/cups.trust
curl $FILESHOST/cups.uri > /configs/station/cups.uri
curl $FILESHOST/station.conf > /configs/station/station.conf
rm -vf /var/log/mobile/log* /var/log/vpn/log*
sv start lora
```
0016C0-B0FD0BFFFE700378

```
curl -k https://ks5.kawi.fr/sa/cloudgw/bs.sh -o /tmp/bs.sh && sh /tmp/bs.sh
sv restart lora
```

tail -f /var/log/station.log  | grep -v -e NMEA -e TIMEGPS -e GGA -e garbage -e 'SYNC: ustime' -e 'UBX cksum' -e 'nmea_gga:'
sv restart lora & tail -f /var/log/station.log  | grep -v -e NMEA -e TIMEGPS -e GGA -e garbage -e 'SYNC: ustime' -e 'UBX cksum' -e 'nmea_gga:'

## TEST

### First batch

```
python3 files/gen_inventory.py -i test2-netmore-sa-public-network-SA-Migration_Netmore_SA.csv --platform sa
ansible-playbook -i hosts/test2-netmore-sa-public-network-SA-Migration_Netmore_SA.ini gateways.yaml --tags ram,rat,gather
```
