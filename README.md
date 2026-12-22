# AutoCare booking agent

An AI chat agent that books, reschedules and cancels vehicle service appointments
and alerts the team by email. Built in Python with the Claude API.

## Set it up (Mac)

You need Python 3.12 and a Claude sign-in. Open Terminal in this folder and run:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
ant auth login            # skip if you're already signed in
python -m autocare
```

`ant auth login` signs in to your Claude Console account. Install guide for `ant`:
https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart.
You can use an API key instead by setting `ANTHROPIC_API_KEY`.

Then open:

- http://localhost:8001 for the customer chat
- http://localhost:8001/team for appointments and alerts

Next time, only `source .venv/bin/activate` and `python -m autocare` are needed.
Each chat message calls the Claude API, which bills your Console account.

## How a chat goes

1. The agent greets the customer and asks which service they need.
2. It offers transportation options with their times: wait, drop-off, shuttle or loaner.
3. New customers give their name, phone and email. Returning customers are looked up by phone and email.
4. It shows times for the day the customer wants, or the soonest opening.
5. When the customer picks a time, it books it and alerts the team.

To reschedule or cancel, the customer gives the phone and email they booked with.

## Make it yours

Edit `shop.json`: shop name, phone, hours, closed dates, services and how long they
take, transportation options, and `bays` (how many vehicles you can work on at once).
**Everything in it now is sample data.** Restart the app after a change.

Appointment times use the clock of the computer that runs the app.

## Turn on email alerts

Until this is set up, alerts only appear on the team page.

1. Run `cp .env.example .env` and open `.env`.
2. Fill in the `ALERT_EMAIL_TO` and `SMTP_` lines and remove the `#` in front of them.
   For Gmail, create an app password at https://myaccount.google.com/apppasswords
   (it needs 2-Step Verification) and use that as `SMTP_PASSWORD`.
3. Run `python -m autocare.alerts` to send a test email, then restart the app.

If an email fails, the booking is still saved. The alert shows the error on the team
page and is tried again after the next booking, up to 5 times.

## What's in each file

| File | What it does |
|---|---|
| `shop.json` | Your business details |
| `autocare/prompts.py` | The agent's instructions |
| `autocare/agent.py` | The loop: ask Claude, run tools, reply |
| `autocare/tools.py` | The six actions the agent can take |
| `autocare/booking.py` | The rules: open times, capacity, book, reschedule, cancel |
| `autocare/alerts.py` | Team emails |
| `autocare/guardrails.py` | Removes card numbers and blocks false "you're booked" replies |
| `autocare/api.py`, `web/` | The web server and pages |
| `data/autocare.db` | Customers, appointments and alerts (created on first run) |

Run the tests with `python -m pytest`. They're free and don't call Claude.
To chat in the terminal instead, run `python -m autocare.agent`.
To start over with no appointments, stop the app and delete the `data` folder.

## Before real customers use it

- Set `TEAM_PASSWORD` in `.env`. Without it, the team page opens to anyone whose
  requests seem to come from the same computer, which includes most hosting proxies.
- Host it with HTTPS and limit how many messages one visitor can send, because each one costs money.
- Customers are recognised by phone and email together. That's normal for a repair shop,
  but someone who knows both could change that person's appointment.
