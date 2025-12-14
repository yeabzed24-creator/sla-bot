from flask import Flask, request, jsonify
from apscheduler.schedulers.background import BackgroundScheduler
from telegram import Bot
from datetime import datetime, timedelta
import sqlite3

# Telegram setup
BOT_TOKEN = "YOUR_BOT_TOKEN"
CHAT_ID = "YOUR_CHAT_ID"
bot = Bot(token=BOT_TOKEN)

# Flask app
app = Flask(name)

# Scheduler for alerts
scheduler = BackgroundScheduler()
scheduler.start()

# Database path
DB_PATH = 'sla_bot.db'
# Initialize SQLite database
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
    CREATE TABLE IF NOT EXISTS cases (
        case_id TEXT PRIMARY KEY,
        bank TEXT,
        branch TEXT,
        district TEXT,
        assigned_technician TEXT,
        created_at TEXT,
        resolved_at TEXT,
        sla_hours INTEGER DEFAULT 7,
        status TEXT DEFAULT 'OPEN',
        penalized INTEGER DEFAULT 0
    )
    ''')
    conn.commit()
    conn.close()

# Run database setup
init_db()
@app.route('/webhook', methods=['POST'])
def webhook():
    data = request.json
    case_id = data['case_id']
    bank = data.get('bank','Unknown')
    branch = data.get('branch','Unknown')
    district = data.get('district','Unknown')
    assigned_technician = data.get('assigned_technician','Unknown')
    created_at = data['created_at']
    status = data['status']

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # Insert new case or update resolved
    if status.upper() == 'OPEN':
        c.execute('''
            INSERT OR IGNORE INTO cases(case_id, bank, branch, district, assigned_technician, created_at, status)
            VALUES (?,?,?,?,?,?,?)
        ''', (case_id, bank, branch, district, assigned_technician, created_at, status))
        conn.commit()
        conn.close()
        # Alerts will be scheduled later
    elif status.upper() == 'RESOLVED':
        resolved_at = datetime.now().isoformat()
        c.execute("UPDATE cases SET resolved_at=?, status='RESOLVED' WHERE case_id=?", (resolved_at, case_id))
        conn.commit()
        conn.close()

    return jsonify({"success": True})
    # Function to send alert
def send_alert(case_id, hr):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT branch,district,assigned_technician,status,created_at FROM cases WHERE case_id=?", (case_id,))
    row = c.fetchone()
    conn.close()

    if not row:
        return

    branch, district, tech, status, created_at = row
    if status != 'OPEN':
        return  # Already resolved

    if hr == 6:
        text = f"🚨 Case {case_id} – ONLY 1 HOUR LEFT – Assigned: {tech} – {district} District"
    elif hr == 7:
        text = f"❌ Case {case_id} – SLA BREACHED – Assigned: {tech} – {district} District"
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("UPDATE cases SET penalized=1,status='PENALIZED' WHERE case_id=?", (case_id,))
        conn.commit()
        conn.close()
    else:
        text = f"Case {case_id} – {branch} ({district}) – Assigned: {tech} – SLA in progress ({hr}/7 hrs)"

    bot.send_message(chat_id=CHAT_ID, text=text)

# Function to schedule alerts for a new case
def schedule_alerts(case_id, created_at, sla_hours=7):
    created_dt = datetime.fromisoformat(created_at)
    alerts = [3,5,6, sla_hours]  # hours for alerts
    for hr in alerts:
        run_time = created_dt + timedelta(hours=hr)
        scheduler.add_job(func=send_alert, trigger='date', run_date=run_time, args=[case_id, hr])
        # Function to generate daily report
def generate_daily_report():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    today = datetime.now().date()
    c.execute("SELECT case_id, bank, branch, district, assigned_technician, created_at, resolved_at, sla_hours, penalized FROM cases")
    rows = c.fetchall()
    conn.close()

    report = f"📊 SLA Daily Report – {today}\n\n"
    report += "CaseID | Bank | Branch | District | Technician | Resolved In | SLA Status\n"
    report += "-"*80 + "\n"

    for row in rows:
        case_id, bank, branch, district, tech, created_at, resolved_at, sla_hours, penalized = row
        if resolved_at:
            start = datetime.fromisoformat(created_at)
            end = datetime.fromisoformat(resolved_at)
            delta = end - start
            days = delta.days
            hours, remainder = divmod(delta.seconds, 3600)
            minutes = remainder // 60
            if days >= 1:
                resolved_in = f"{days} day{'s' if days>1 else ''} {hours}h"
            else:
                resolved_in = f"{hours}h {minutes}m"
        else:
            resolved_in = "OPEN"

        sla_status = "❌ Penalized" if penalized else "✅ Within SLA"
        report += f"{case_id} | {bank} | {branch} | {district} | {tech} | {resolved_in} | {sla_status}\n"

    bot.send_message(chat_id=CHAT_ID, text=report)
    # Function to generate weekly report
def generate_weekly_report():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    today = datetime.now().date()
    start_week = today - timedelta(days=7)

    c.execute('''
        SELECT case_id, bank, branch, district, assigned_technician, created_at, resolved_at, sla_hours, penalized 
        FROM cases
        WHERE date(created_at) BETWEEN ? AND ?
    ''', (start_week.isoformat(), today.isoformat()))
    rows = c.fetchall()
    conn.close()

    total_cases = len(rows)
    resolved_in_sla = 0
    total_seconds = 0
    district_summary = {}
    tech_summary = {}
    penalized_count = 0

    for row in rows:
        case_id, bank, branch, district, tech, created_at, resolved_at, sla_hours, penalized = row
        if resolved_at:
            start = datetime.fromisoformat(created_at)
            end = datetime.fromisoformat(resolved_at)
            delta = end - start
            total_seconds += delta.total_seconds()
        else:
            delta = None

        if resolved_at and delta.total_seconds()/3600 <= sla_hours:
            resolved_in_sla += 1
        if penalized:
            penalized_count += 1

        district_summary.setdefault(district, {"total":0,"penalized":0})
        district_summary[district]["total"] += 1
        if penalized:
            district_summary[district]["penalized"] += 1

        tech_summary.setdefault(tech, {"total":0,"penalized":0})
        tech_summary[tech]["total"] += 1
        if penalized:
            tech_summary[tech]["penalized"] += 1

    avg_seconds = total_seconds/total_cases if total_cases>0 else 0
    avg_hours = int(avg_seconds//3600)
    avg_minutes = int((avg_seconds%3600)//60)

    report = f"📊 SLA Weekly Report – {start_week} to {today}\n\n"
    report += f"Total Cases: {total_cases}\n"
    report += f"Resolved in SLA: {resolved_in_sla}\n"
    report += f"Penalized: {penalized_count}\n"
    report += f"Average Resolution Time: {avg_hours}h {avg_minutes}m\n\n"

    report += "By District:\n"
    for district, data in district_summary.items():
        report += f"- {district}: {data['total']} cases, {data['penalized']} penalized\n"

    report += "\nBy Technician:\n"
    for tech, data in tech_summary.items():
        report += f"- {tech}: {data['total']} cases, {data['penalized']} penalized\n"

    bot.send_message(chat_id=CHAT_ID, text=report)
    # Schedule daily report at 18:00 every day
scheduler.add_job(generate_daily_report, 'cron', hour=18, minute=0)

# Schedule weekly report every Sunday at 18:00
scheduler.add_job(generate_weekly_report, 'cron', day_of_week='sun', hour=18, minute=0)
# Schedule daily report at 18:00 every day
scheduler.add_job(generate_daily_report, 'cron', hour=18, minute=0)

# Schedule weekly report every Sunday at 18:00
scheduler.add_job(generate_weekly_report, 'cron', day_of_week='sun', hour=18, minute=0)