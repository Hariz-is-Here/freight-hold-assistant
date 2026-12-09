import smtplib
from email.message import EmailMessage


def address(staff: dict, domain: str) -> str:
    return staff["email"] or f"{staff['username']}@{domain}"


def send_due(conn, minutes: int, smtp_host: str, smtp_port: int, sender: str, base_url: str, domain: str) -> int:
    sent = 0
    supervisors = conn.execute("select username, email from staff where role = 'supervisor' and active").fetchall()
    while True:
        row = conn.execute(
            """select t.id, s.username, s.email from tickets t left join staff s on s.id = t.assigned_to
               where t.status = 'Pending review' and t.reminder_sent_at is null and t.drafted_at < now() - make_interval(mins => %s)
               order by t.id limit 1 for update of t skip locked""",
            (minutes,),
        ).fetchone()
        if not row:
            conn.commit()
            return sent
        to = sorted({address(s, domain) for s in supervisors} | ({address(row, domain)} if row["username"] else set()))
        message = EmailMessage()
        message["From"], message["To"] = sender, ", ".join(to)
        message["Subject"] = f"Ticket {row['id']} has waited more than {minutes} minutes for review"
        message.set_content(f"A drafted reply is waiting for review.\n\nOpen it here (sign-in needed): {base_url.rstrip('/')}/tickets/{row['id']}\n")
        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as smtp:
            smtp.send_message(message)
        conn.execute("update tickets set reminder_sent_at = now() where id = %s", (row["id"],))
        conn.execute("insert into ticket_changes (ticket_id, actor, action, after) values (%s, 'reminder', 'reminder emailed', %s)", (row["id"], f"{len(to)} recipients"))
        conn.commit()
        sent += 1
