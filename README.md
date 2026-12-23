# Club Event Portal

A free, open-source web application for running club events:

1. **Club proposes** an event (short form).
2. **Student Welfare Office approves**, rejects, or requests changes.
3. The event happens.
4. **Club uploads the report** (attendance, photos, bills, outcomes).
5. **Office verifies** the report. The event is closed and archived permanently.

It works in any browser (Windows, Mac, Linux, Android, iPhone) and can be installed on phones like an app.
There are no licence fees: everything used here is open-source.

---

## Contents
1. [What it does](#1-what-it-does)
2. [Try it on your laptop (10 minutes)](#2-try-it-on-your-laptop-10-minutes)
3. [Install on the server PC](#3-install-on-the-server-pc)
4. [First-time setup inside the portal](#4-first-time-setup-inside-the-portal)
5. [Put it on the internet (free HTTPS)](#5-put-it-on-the-internet-free-https)
6. [Daily reminders and nightly backups](#6-daily-reminders-and-nightly-backups)
7. [Installing on phones](#7-installing-on-phones)
8. [Changing the rules](#8-changing-the-rules)
9. [Everyday admin tasks](#9-everyday-admin-tasks)
10. [Troubleshooting](#10-troubleshooting)

---

## 1. What it does

| Who | Can do |
|---|---|
| **Club office bearers** (President, Vice President, Secretary, Treasurer) and **faculty coordinators** | Create, edit and submit proposals; upload reports and photos; see their club's history |
| **Club members** | See their club and all approved events |
| **Student Welfare Office** | Approve / reject / request changes; verify reports; see everything; download CSV; print the annual report |
| **Management (view only)** | Dashboards, all events, annual report, CSV, with no buttons to change anything |
| **Administrator** | Manage clubs, users, venues and academic years in the Admin screen |

**Built-in rules** (all adjustable, see section 8):
- A proposal must be submitted **10 days** before the event.
- The report is due **7 days** after the event.
- **A club with an overdue report cannot submit new proposals.**
- The office is reminded when a proposal waits more than **3 days**.
- **Venue clashes** are flagged automatically.
- Every action is recorded permanently in the event's history: who did it, when, and their comment.

**What is stored:** proposals, decisions with reasons, reports, attendance sheets, bills, photos (compressed automatically), and the full history of every event, organised by academic year and club. Uploaded files are private: only logged-in users with permission can open them. The exceptions are the college logo and the posters of approved events, which everyone can see.

---

## 2. Try it on your laptop (10 minutes)

Works on Windows, Mac or Linux. You need **Python 3.10 or newer** (free, from python.org; on Windows, tick "Add Python to PATH" while installing).

Open a terminal (Windows: *Command Prompt*) inside this folder and run:

```bash
# Mac / Linux
python3 -m venv venv
source venv/bin/activate
export DEBUG=1
```
```bat
:: Windows (Command Prompt)
python -m venv venv
venv\Scripts\activate
set DEBUG=1
```
Then, on any system:
```bash
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

Open **http://127.0.0.1:8000** and log in with any of these (password `demo12345`):

| Username | Sees the portal as |
|---|---|
| `office` | Student Welfare Office |
| `viewer` | Management (view only) |
| `ai_president` | A club president |
| `robotics_president` | A club with an overdue report (blocked) |
| `ai_member1` | An ordinary member |

The demo data is only for trying it out. The real server starts empty.

---

## 3. Install on the server PC

> **Want it online today for a pilot, with no server PC?** Use the free PythonAnywhere guide: [`deploy/PYTHONANYWHERE.md`](deploy/PYTHONANYWHERE.md).

**Hardware:** any desktop with **8 GB RAM and an SSD**, kept on 24/7 (ideally on a UPS).
**Software:** **Ubuntu 24.04 LTS** (free). All commands below run in the Ubuntu terminal.

### 3.1 Install Docker (free)
```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```
Log out and log in again once.

### 3.2 Copy the portal and configure it
Copy this whole folder to the server, for example to `/opt/clubportal`, then:
```bash
cd /opt/clubportal
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(50))"   # copy the output
nano .env
```
In `.env`, change:
- `SECRET_KEY` to the random text you just generated
- `POSTGRES_PASSWORD` to any long password
- Option A: replace `192.168.1.50` with **this PC's IP address** (find it with `hostname -I`)
- `SITE_NAME` / `OFFICE_NAME` to the names you want shown

Save with `Ctrl+O`, `Enter`, `Ctrl+X`.

### 3.3 Start it
```bash
docker compose up -d --build
docker compose exec web python manage.py createsuperuser
```
The second command creates **your administrator login**.

Open `http://<server-IP>` from any computer on the campus network. It restarts automatically after power cuts and reboots.

---

## 4. First-time setup inside the portal

Log in as the administrator and open **Admin** (top menu):

1. **Academic years**: check the dates of the current year (created automatically, July to June).
2. **Venues**: add halls, labs and grounds (needed for clash detection).
3. **Clubs and users**: the fastest way is the CSV import below. You can also add them by hand in Admin.

### Import all clubs and users at once
Fill in `members_template.csv` (open it in Excel and save as CSV). Roles:

| role | Meaning |
|---|---|
| `president`, `vice_president`, `secretary`, `treasurer` | Office bearers (can propose and report) |
| `member` | Ordinary member |
| `coordinator` | Faculty coordinator of that club (can propose and report) |
| `office` | Student Welfare Office staff (leave `club` empty) |
| `viewer` | Management, read-only (leave `club` empty) |

Then:
```bash
docker compose exec -T web python manage.py import_members /dev/stdin --dry-run < members.csv   # check first
docker compose exec -T web python manage.py import_members /dev/stdin < members.csv
```
New accounts get random passwords, which are printed on screen. Share them privately and ask users to change theirs (top menu: **Password**).

**New year handover:** when office bearers change, import the new list (new memberships are tied to the current academic year). Include all the new office bearers and members in one import: as soon as a club has an office bearer for the new year, its memberships from earlier years stop working. Until then the old team keeps its access, so nobody is locked out on the first day. Memberships with no academic year never expire; untick *Is active* on those by hand. Faculty coordinators are not tied to a year.

---

## 5. Put it on the internet (free HTTPS)

To let people use the portal from home or on mobile data, ask the IT team:

> Please create a DNS **A record** `clubs.<our-domain>` pointing to our public IP, and forward **ports 80 and 443** to the server PC `<server-IP>`.

Then in `.env`, comment out Option A and fill in **Option B** with that address, and run:
```bash
docker compose up -d
```
Caddy (included) gets a free HTTPS certificate from Let's Encrypt automatically and renews it.

---

## 6. Daily reminders and nightly backups

**Email (free):** fill in the `EMAIL_...` lines in `.env` using an existing institutional email account. For Google Workspace or Gmail, create an *App password* for that account. Then run `docker compose up -d`. Emails go out on every status change.

**Schedule reminders and backups:** run `crontab -e` and paste the two lines from `deploy/cron.example` (change the folder path if needed).
- Reminders at 8:45 AM: clubs with reports due or overdue, plus a daily summary for the office.
- Backup at 1:30 AM: database and all files go to `backups/`, and the last 30 days are kept. Check `data/backup.log` now and then: each night should say `backup OK`. After `backup FAILED`, no old backups are deleted.

**Keep a second copy** on another disk or a USB drive:
```bash
BACKUP_COPY_TO=/media/usb ./deploy/backup.sh
```
**Restore** (replaces current data):
```bash
./deploy/restore.sh backups/2027-01-15_0130
```

---

## 7. Installing on phones

Once the portal is on HTTPS (section 5):
- **Android (Chrome):** open the link, then tap **Install** on the banner, or use menu ⋮ → **Install app** / **Add to Home screen**.
- **iPhone (Safari):** Share → **Add to Home Screen**.

It opens full-screen with its own icon. Phones only offer the install option on HTTPS. On plain campus HTTP, people simply use the browser.

---

## 8. Changing the rules

Edit these lines in `.env`, then run `docker compose up -d`:

| Setting | Default | Meaning |
|---|---|---|
| `MIN_LEAD_DAYS` | 10 | Days before the event a proposal must be submitted (0 = no limit: an event can be proposed until it ends) |
| `REPORT_DUE_DAYS` | 7 | Days after the event to upload the report |
| `DECISION_DAYS` | 3 | Office target for decisions (used for reminders) |
| `BLOCK_ON_OVERDUE_REPORT` | true | Block new proposals while a report is overdue |
| `MIN_REPORT_PHOTOS` / `MAX_REPORT_PHOTOS` | 3 / 12 | Photo limits per report |
| `MAX_UPLOAD_MB` | 15 | Maximum size of one uploaded file |
| `LOGIN_MAX_FAILURES` / `LOGIN_LOCK_MINUTES` | 5 / 15 | Wrong passwords allowed per username and address, and how long the pause lasts (0 failures = off) |

---

## 9. Everyday admin tasks

### Analytics
The **Analytics** tab depends on who is logged in: the office sees whether proposals and reports are on time, management sees what the clubs achieved, and each club sees only its own figures. Everyone can choose the academic year and download the page as PDF or Excel (CSV). No student names or contact details appear.

Management accounts (group *Management (view only)*) can open and download but never change anything, even if someone also gives them a role in a club. Do not tick *Staff status* for them.

### Show the portal with sample data
`python manage.py sample_data add` puts 6 sample clubs and 30 events, with posters, photos and reports, in the portal and prints one new password for the sample accounts. `python manage.py sample_data remove` takes them out again, together with every event that a sample account created. Nothing else changes. If a club with the same name exists, the sample club gets "(sample)" after its name. Keep the password private: the sample management account can see all clubs, like every management account. Until then the sample events count in the analytics and appear on the page for students.

### Page for students (no login)
`/whats-on/` shows approved events that are happening now or coming up, to anyone. Share the link or print it as a QR code. Each event has its poster, date, venue, club and description, and buttons for registration and the Instagram post.

The club adds the poster and links on the event page → **Page for students → Poster and links**, before or after approval, until the event ends. No second approval is needed; the office can correct or remove them, and the event's history shows every change. Links must start with `https://`.

Never shown there: budget, report, remarks, history, resource person, names of people, the proposal's attachment and check-in lists. A cancelled event disappears at once.

### Printed event reports
Every club report prints in the same format. Set it up once:
1. Admin → **Report design**: upload the college logo. It is printed at the top of every report, and shown on the login page, in the menu and on the check-in form (everyone can see it there without logging in).
2. Admin → **Clubs**: enter each club's **short form for reports**, for example `DRONE`, and save.
   The **animation** beside it is the small moving picture on the club's pages. Left empty, it is chosen from the club's name.

Clubs fill in the report as usual; the *Results* questions depend on the type of event. **Download report (PDF)** on the event page gives an A4 report to print and sign. It is marked DRAFT until the office accepts the report.

The reference, for example `Atria/DRONE/2026-27/001`, is given when the club first submits the report. The year is the academic year of the event, and each club starts at 001 every year. The club can type a different last number in the report form, before submitting or when the report is sent back; two reports of a club cannot have the same number in a year. Later automatic numbers continue after the highest one. A report submitted before its club had a short form is numbered when the short form is entered.

### When storage is nearly full
Never delete reports to free space: their numbers would leave the analytics, and the files would stay on the disk. (Admin no longer allows deleting a submitted report.) Archive the files instead: **Reports → Archive old files** (office only).
1. Choose the academic year and, if it is large, one club. Only events with an accepted report are included.
2. Download the ZIP. It has each printed report with its photos, attendance sheet, bills, attachment and poster. Keep it in two safe places; it contains private files.
3. Type the code from `ARCHIVE CODE.txt` in the ZIP. The portal then removes only those files. The text of the reports and the analytics stay.

To put files back, copy the folders from the ZIP into `data/media`, then clear the archive date: `python manage.py shell -c "from events.models import EventReport; EventReport.objects.filter(event_id=12).update(files_archived_at=None)"`.

### QR check-in at events
1. On the day (from 3 hours before the start), the club opens the event → **Open check-in** → **Start check-in** and shows the QR code on a projector or phone.
2. Participants scan it and fill in a short form. They need no account. Visitors from other colleges can check in when the proposal's audience is *Open to outside participants*; anyone else can be added by hand.
3. The code changes every minute, so a forwarded link soon stops working, and each phone and each USN can check in once.
4. The list becomes the attendance sheet in the event report. Emails and phone numbers are left out of that sheet; only the club's office bearers and coordinators and the office can see them.

Edit the departments offered on the form in Admin → Departments. To erase someone's data on request, use Admin → Attendees.

| Task | How |
|---|---|
| Give someone Student Welfare Office access | Admin → Users → select user → Groups: *Student Welfare Office* (and tick *Staff status* if they need the Admin screen) |
| Reset a forgotten password | Top menu → **Passwords** → search for the person → **Reset password**. Give them the temporary password shown; they must choose their own after logging in. No email needed |
| Reset a password for an office or Admin account | The same page, logged in as the administrator |
| Add a venue | Admin → Venues → Add |
| Start a new academic year | Happens by itself when the current year ends, using the same dates one year later. To use different dates, edit or add the year in Admin → Academic years |
| Export everything for accreditation or audit | Events page → **Download Excel (CSV)**; Reports page → **Print / Save PDF** |
| Update the portal software | Replace the code files (keep `.env` and `data/`), then `docker compose up -d --build` |
| See logs | `docker compose logs -f web` |

**Where data lives:** `data/postgres` (database), `data/media` (uploaded files, organised as `year/club/event-N/`), and `backups/`.

---

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| Portal does not start, log says "SECRET_KEY is not set" | Put a long random `SECRET_KEY` in `.env` (section 3.2), then `docker compose up -d` |
| "Too many wrong passwords" | Wait 15 minutes and try again |
| "Bad Request (400)" | The address you typed is not in `ALLOWED_HOSTS` in `.env` |
| "CSRF verification failed" on login | Add the exact address (with `http://` or `https://`) to `CSRF_TRUSTED_ORIGINS` |
| Login keeps returning to the login page on plain HTTP | Set `SECURE_COOKIES=false` (only for campus HTTP; use `true` with HTTPS) |
| Site not reachable from other PCs | Check the server IP, and that the firewall allows port 80: `sudo ufw allow 80,443/tcp` |
| Emails not arriving | Check the `EMAIL_...` settings; see `docker compose logs web` for "Could not send email" |

After any `.env` change, run `docker compose up -d`.

---

**Technology (all open-source):** Python · Django 5.2 LTS · PostgreSQL 16 · Caddy · Docker · Pillow · ReportLab · Carlito font (SIL Open Font License).
**Run the automated tests:** `DEBUG=1 python manage.py test events`