# Hosting on PythonAnywhere (free, for the pilot)

You get a live HTTPS address, `https://USERNAME.pythonanywhere.com`, with no server PC and no IT request.

**Free plan limits:**
- 512 MB of storage, which is enough for roughly 1,000 compressed report photos
- The site must be renewed **once a month** with one click
- No daily reminder emails
- Outgoing email may not work

This makes it right for a pilot. Move to the college server for permanent use.

---

## 1. Create the account
1. Go to **pythonanywhere.com**, then **Pricing & signup**, then **Create a Beginner account**.
2. **The username becomes the web address**: `USERNAME.pythonanywhere.com`. Choose it carefully, for example `clubsportal`.

## 2. Upload the package
**Files** tab, then **Upload a file**, then select `club-event-portal.zip`.

## 3. Install (Bash console)
Open the **Consoles** tab and click **Bash**. Paste these lines one at a time and press Enter after each:

```bash
unzip -q club-event-portal.zip
mkvirtualenv portal --python=python3.12
pip install "Django>=5.2,<5.3" whitenoise Pillow segno reportlab
cd ~/clubportal
cp deploy/pythonanywhere.env .env
sed -i "s/USERNAME/$USER/g" .env
sed -i "s/CHANGE-ME/$(python -c 'import secrets; print(secrets.token_urlsafe(50))')/" .env
python manage.py migrate
python manage.py setup_portal
python manage.py collectstatic --noinput
python manage.py createsuperuser
```
The last command asks for **your admin username and password**.

If `python3.12` isn't available, use the newest Python 3 offered (3.10 to 3.13 all work). Pick the same version in step 4.

## 4. Create the web app (Web tab)
1. Click **Add a new web app**, then **Next**, then **Manual configuration** (not "Django"), then **Python 3.12**, then **Next**.
2. Under **Code**:
   - Source code: `/home/USERNAME/clubportal`
   - Working directory: `/home/USERNAME/clubportal`
3. Under **Virtualenv**, enter `/home/USERNAME/.virtualenvs/portal`.
4. Click the **WSGI configuration file** link, **delete everything** in it, paste this, change `USERNAME`, and click **Save**:
   ```python
   import os, sys
   path = "/home/USERNAME/clubportal"
   if path not in sys.path:
       sys.path.insert(0, path)
   os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
   from django.core.wsgi import get_wsgi_application
   application = get_wsgi_application()
   ```
5. Under **Security**, set **Force HTTPS** to **Enabled**. Leave **Password protection** disabled once people use the portal: it would also ask everyone who scans a check-in QR code for a password.
6. Click the green **Reload** button at the top.

Open `https://USERNAME.pythonanywhere.com` and log in with your admin account.

## 5. Add clubs and users
- **By hand:** top menu **Admin**. Add Venues, Clubs (with members) and Users.
- **From a CSV:** fill `members_template.csv`, upload it on the **Files** tab into `clubportal/`, then in a Bash console:
  ```bash
  workon portal && cd ~/clubportal
  python manage.py import_members members_template.csv
  ```
  New accounts and passwords are printed. Share them privately.

## 6. Keep it running (monthly)
**Web** tab, then click **"Run until 1 month from today"**. PythonAnywhere emails you before it expires.

## Optional: demo data for a presentation
```bash
workon portal && cd ~/clubportal && python manage.py seed_demo
```
**Before the real pilot, remove the demo data:**
```bash
workon portal && cd ~/clubportal
rm -rf data && python manage.py migrate && python manage.py setup_portal && python manage.py createsuperuser
```
Then click **Reload** on the Web tab.

## After changing `.env` or the code
After changing the code, first update the database and styling:
```bash
workon portal && cd ~/clubportal
pip install segno reportlab
python manage.py migrate && python manage.py collectstatic --noinput
```
Then (or after changing only `.env`) click **Reload** on the Web tab.

## Problems
- **"Something went wrong"** or a 500 error: on the Web tab, open the **Error log** link and read the last lines.
- **"Bad Request (400)":** the username in `.env` is wrong. Run `cat ~/clubportal/.env` and check `ALLOWED_HOSTS`.
- **No styling, plain-text page:** run `python manage.py collectstatic --noinput`, then Reload.

## Moving to the college server later
On the **Files** tab, download `clubportal/data/db.sqlite3` and the `clubportal/data/media` folder. The college server setup in the README starts fresh on PostgreSQL. If pilot data needs to be carried over, ask for a migration step.
