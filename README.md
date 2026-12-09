# Records Box Registry

A web app for QR-coded archive boxes, binders and magazine files, built for the
National Archives of the Philippines (NAP) records workflow: register boxes,
print labels, scan a label to see its contents and location, log retrievals,
and prepare disposal requests. This is Phase 2 of the Campus 06 pilot. It
imports the Phase 1 spreadsheet directly.

## Offline / personal use (start here)

Runs on one computer with no server and no internet (internet is needed once, to install).

1. Install Python 3.10+ from python.org (Windows: tick **"Add python.exe to PATH"**).
2. Download this repository (Code → Download ZIP) and unzip it somewhere permanent, e.g. `Documents\records-box-registry`.
3. **Windows:** double-click `start-offline.bat`. **Mac/Linux:** run `./start-offline.sh`.
4. The first time, it installs what it needs and asks you to create a username and password.
5. The browser opens http://127.0.0.1:8000/. Close the black window (or press Ctrl+C) to stop.

What's different offline:
- **QR codes carry the box details as text** (`REGISTRY_QR_MODE=text`, the default). Any phone camera shows the box ID, title, period, retention and disposal, one per line, with no app and no network. Location isn't in the QR, because boxes move and a printed code can't be updated; type or scan the ID on the dashboard to see where a box is now. Confidential boxes show only the ID. Scanning doesn't open the app, because there's no server for a phone to reach.
- **Finding a box:** type its ID in the dashboard's "Go to box" field, or plug in a USB QR scanner (it types like a keyboard) and scan the label into that field.
- **Only this computer can open the app.** It listens on 127.0.0.1 only.
- **Backups:** every start saves a copy of the database to `backups/` and keeps the latest 30. That folder is on the same disk, so **also copy `backups/` to a USB drive or another computer regularly.** To back up straight to a drive: `python manage.py backup_db --to E:\records-backups`. To restore: stop the app, then copy a backup over `db.sqlite3`.
- Your data is in `db.sqlite3` in this folder. When the web version goes live, the same data moves across, so nothing is retyped.

Before switching to the web version later: set `REGISTRY_QR_MODE=link` and `REGISTRY_BASE_URL`, then reprint labels. Text-mode labels stay readable but won't open the app.

## What it does

| Area | Where |
|---|---|
| Add/edit boxes, folders, series; movement log; disposal batches | `/admin/` (Django admin) |
| Dashboard: counts, checked-out and overdue boxes, recent movements, jump to box ID | `/` |
| Box page (opened by a link QR on the web version, or from the dashboard search offline); log retrieval / return | `/b/<box id>/` |
| Label printing: CRMU label 50×160 mm (default), storage box 100×70 mm, binder spine 58×190 mm, magazine file 80×150 mm | **Print labels** in the top menu or dashboard (search, tick, print), the **Print label** button on a box page, or Boxes list → "Print labels" action |
| Boxes eligible for a Request for Authority to Dispose (+ CSV) | `/disposal/` |
| Series inventory for the Records Inventory and Appraisal / draft RDS (+ CSV) | `/series-inventory/` |

### CRMU label (50×160 mm)
The campus's own label format, with the box ID and QR code added. Set it up once in **Admin › Campuses**: university name, college name, campus name (as printed, e.g. SAN JOSE CAMPUS), unit name, and upload the seal (PNG or JPG). The seal is stored in the database, so the daily backup includes it.

| Label row | Comes from |
|---|---|
| Big title | the box's **Title on label** (e.g. *QCE of the NBC No. 461*), or the series title if blank |
| Period Covered, Volume, Records Medium, Restriction | the box |
| Time Value | the series' final disposition: Permanent or Transfer to NAP = Permanent, Dispose = Temporary |
| Utility Value | the series' Adm / F / L / Arc ticks |
| Retention Period, Active, Storage | the series (GRDS/RDS item, years) |
| Disposition Provision | worked out from the series' approval and retention |
| Checked by, Date checked | the box; leave blank to write by hand |

Long titles shrink to fit. If a title is too long for a readable QR code, the code shortens the title; the box ID is always kept. Print at 100% scale ("Actual size") with background graphics on, or the navy frame won't print.

### Rules the app enforces
- **Box IDs** are `CAMPUS-OFFICE-YEAR-SEQ` (e.g. `06-ADMIN-2026-0001`). The next number is taken automatically, two people can't get the same one, and the ID can't change after saving.
- **Retention** is *Provisional* until a Records Officer approves the series. Approval requires a GRDS or approved Agency RDS item number and a retention period. An ISO procedure can't be approved, because it isn't NAP authority. If a non-officer edits an approved series' retention terms, it drops back to Provisional.
- **Labels and scan pages** say `PROVISIONAL – DO NOT DISPOSE` until the series is approved. The eligible year is the year of the box's *Date to* plus total retention years. Check this counting rule against your RDS.
- **Disposal**: a disposal batch can only be finalized with a NAP authority number and date, method, date disposed and witness, and only for boxes whose retention has ended. Finalizing marks the boxes Disposed (or Transferred to NAP) and writes the movement log.
- **Movement log** entries can be added but never edited or deleted.
- **Access**: Public boxes are visible to anyone who scans. Restricted boxes need a sign-in. Confidential boxes are visible only to Records Officers and Custodians, and are hidden from Viewers everywhere, including lists and labels.

### Roles (`python manage.py setup_roles`)
| Group | Can |
|---|---|
| Records Officer | Everything, including approving retention and finalizing disposal |
| Records Custodian | Add/edit boxes and folders, log movements, draft series; sees confidential boxes |
| Viewer | Read-only; never sees confidential boxes |

Users need **staff status** to use the admin screens. Add each user to exactly one group.

## Run it on a laptop (try-out)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py setup_roles
python manage.py createsuperuser
python manage.py import_register Records_Register_Campus06.xlsx --dry-run   # check first
python manage.py import_register Records_Register_Campus06.xlsx
python manage.py runserver
```

Open http://localhost:8000/admin/ and set the Campus name, then add users. Without
settings it uses SQLite and `DEBUG=on`. That's fine for trying it out, but not for real records.

### Importing the Phase 1 spreadsheet
`import_register` reads the Lists, Series, Boxes, Folders and Movements sheets
by column header. It skips rows marked "Example row", runs in one transaction
(any error rolls everything back and names the sheet and row), and is safe to re-run.
A series marked Approved in the spreadsheet is imported as Approved only if it
passes the approval rules; otherwise it comes in as Provisional, with a warning.
Save the spreadsheet in Excel before importing, because the importer reads Excel's saved values.

## Deploy on the campus server

Minimum: one Linux VM (2 vCPU, 4 GB RAM), PostgreSQL 14+, a hostname phones on
campus can reach, and HTTPS. Outline (Ubuntu):

```bash
sudo apt install python3-venv postgresql nginx
sudo -u postgres createuser records -P
sudo -u postgres createdb -O records records
# copy the app to /srv/records-app, then:
cd /srv/records-app && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # fill in, see below
set -a && . ./.env && set +a
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/python manage.py setup_roles
.venv/bin/python manage.py createsuperuser
.venv/bin/gunicorn config.wsgi --bind 127.0.0.1:8001 --workers 3
```

Run gunicorn under systemd with `EnvironmentFile=/srv/records-app/.env`, put
nginx in front with TLS (serve `/static/` from `staticfiles/`), and set:

- `DJANGO_SECRET_KEY`: a long random string, kept secret
- `DJANGO_ALLOWED_HOSTS` / `DJANGO_CSRF_TRUSTED_ORIGINS`: the server's hostname
- `REGISTRY_BASE_URL`: the address printed in every QR code. **Decide it before printing labels.** Changing it later means reprinting, unless you keep a redirect from the old address.

### Before real records go in
- **Backups**: run a nightly `pg_dump` to another machine, and test a restore. The register is the only index to the boxes.
- **Data Privacy Act (RA 10173)**: folder descriptions can name people. Have your Data Protection Officer review access levels, who gets accounts, and where the server sits.
- **Accounts**: one account per person, no shared logins. The movement log is only an audit trail if names are real.
- **Off-campus access**: decide whether the scan page should be reachable off campus. The safe default is campus network or VPN only.

## Tests

```bash
python manage.py test registry
```

36 tests cover box IDs, retention and approval rules, scan-page access, movements,
disposal finalization, label rendering (including the CRMU label and seal upload), offline QR text, backups and the spreadsheet import. They pass on
SQLite and PostgreSQL 16.

## Not built yet
- Bulk add of many boxes at once (use the spreadsheet import for now)
- Scanned document attachments (that's an electronic records management system, a different project)
- Multi-campus permissions (all staff currently see every campus's boxes)
- Email reminders for overdue retrievals
