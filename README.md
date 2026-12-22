# Agent platform

Build AI agents that answer your customers, book appointments and alert your team, and run them from one place.
It works on your own computer. Claude does the thinking, and the platform checks every booking against your rules.

## Start it (Mac)

You need Python 3.10 or newer, and a Claude sign-in (`ant auth login`, or an API key in a `.env` file).

```bash
cd agent-platform
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m desk
```

Open http://localhost:8002 and create your owner login. Keep the Terminal window open while you use the platform, and
stop it with Ctrl+C. Next time you only need:

```bash
cd agent-platform && source .venv/bin/activate && python -m desk
```

## First steps

1. **Agents**: describe your business, or go to **Presets** and create the vehicle service agent.
2. **Configuration**: check the services, hours, transportation times and phone. The preset's details are examples.
3. **Test**: book something the way a customer would.
4. **Engagement**: connect the Gmail that sends alerts. It needs an
   [app password](https://myaccount.google.com/apppasswords), not your normal password. Then add the Gmail of each person
   who should get them.
5. Book again in **Test** and check that the alert arrives.
6. **Go live**.

The **Guide** in the sidebar explains every screen and AI feature.

## Good to know

- **Your data** is in the `data` folder: customers, conversations, logins, and the email app password, which is not
  encrypted. Back the folder up, keep it private and never upload it. Git ignores it.
- **What leaves your computer**: conversation text, photos and your settings go to Claude to write replies. Alerts go
  through your Gmail. During calls, the browser's speech service may process the audio (Chrome uses Google's).
- **Claude Opus 5.6** needs an organization that allows Anthropic's 30-day data retention.
- **Costs**: every reply uses Claude credit. Home shows an estimate, and each agent has a daily limit.
- **Emails to customers** (confirmations and reminders) are off until you turn them on for an agent.
- **Not included**: a real phone number, SMS, WhatsApp, Facebook and Instagram. Each needs an outside account.
- One installation is one company. Run a second copy for a second company.

## Let customers use it

On your own computer, only you can open it. To open it to customers you need an always-on server:

1. Create the owner login on your own computer first. A new installation only accepts that from the same computer.
2. Copy the whole folder, including `data`, to the server and start it there. Run one copy only.
3. Put a web server such as Caddy or nginx in front for HTTPS. Calls and safe logins need it. Set
   `FORWARDED_ALLOW_IPS` to that web server's address so visitor limits count each visitor separately.

## Check the code

```bash
python -m pytest
```

The tests use a stand-in for Claude, so they are free and send no email.
