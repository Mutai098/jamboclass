# JamboClass — local-ready starter website

JamboClass connects Kenyan Kiswahili learners and tutors. It uses Python, Flask, SQLite, HTML, CSS and JavaScript.

## Included in this starter
- Registration is limited to members in Kenya. Learners can register and pay the KSh 500 activation fee. Admins can also create eligible client accounts directly; new client profiles remain hidden until payment is confirmed and the admin enables visibility.
- Managed client profiles: admin can add a photo, learning level/goals, teaching language, online lesson format, hours/day, days/week, preferred schedule, timezone, start date, USD hourly rate, special requirements and private admin notes. Profiles can be confirmed and kept as drafts before publication.
- Tutor directory shows confirmed, non-draft, paid and admin-activated profiles only. Private contact details and admin notes are not displayed in the tutor directory.
- Distinct dark/navy-and-gold admin control room, separate from the member interface. Admin can create eligible clients, edit their WhatsApp/contact details and learning goals, verify payments, and turn paid client profiles visible/hidden for tutors.
- Tutor application workflow and admin coordination: pending → forwarded → accepted/declined.
- Inbox for admin coordination and conversations between members who are assigned to the same proposed/active tuition session or have an existing conversation.
- Kenya-only activation fee: KSh 500. Members can choose Safaricom M-Pesa or Airtel Money in the demo interface. Payment is simulated as successful without sending a request or collecting real money.
- One-month (30-day) tuition period when the admin starts a session.
- Session cancellation reason, refund balance record, and tutor-paid tracking.
- Success/error notices automatically disappear after 4 seconds.
- Responsive layout for desktop and mobile.

## Requirements
- Python 3.10 or newer
- Internet only for downloading Flask and (optionally) loading Google Fonts. The site itself runs locally.

## Run on Windows
1. Extract the ZIP to a folder such as `C:\JamboClass`.
2. Open Command Prompt or PowerShell in that folder.
3. Create a virtual environment:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\activate
   ```
4. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
5. Set an admin password before the first run (recommended):
   ```powershell
   $env:ADMIN_PASSWORD="Use-A-Strong-Unique-Password"
   $env:SECRET_KEY="Use-A-Long-Random-Secret"
   ```
6. Start the website:
   ```powershell
   python app.py
   ```
7. Open `http://127.0.0.1:5000` in your browser.

## Separate administrator login
- Admin login page: `http://127.0.0.1:5000/admin/login`
- Admin dashboard: `http://127.0.0.1:5000/admin` (redirects to the separate admin login unless signed in).
- Admin logout: `http://127.0.0.1:5000/admin/logout`
- Default username: `admin`
- Default email: `admin@jamboclass.local`
- Default password: `ChangeMe123!` only if no `ADMIN_PASSWORD` was set when the database's first admin account was created.

The admin login has its own session key and its own dark navy/gold login screen. The member login page does not link to it. Every admin dashboard/action route requires the separate admin session. Admin accounts are redirected away from member login, and an admin session does not grant access to member-only routes. The admin inbox remains available from the admin control room.

The initial admin user is created only when the database has no admin account. Changing `ADMIN_PASSWORD` later will not change an already-created admin password. Change the initial password immediately and keep the secret values private.

## Main workflow
1. A member registers as a tutor applicant or learner/client.
2. Clients and tutor applicants complete the activation step. In the current demo build, the website simulates a successful payment in the local currency and unlocks the payment gate; no real payment request is sent and no money is collected. The displayed activation fee is KSh 500 in Kenya. Never mark an STK payment paid based only on the request being sent.
3. Admin creates eligible client accounts or learners self-register. Profiles start hidden. Once payment is confirmed, the admin uses the WhatsApp number to coordinate and allocate a tutor, then explicitly makes the profile visible to tutors.
4. Tutors browse active learners and submit applications. The admin reviews, forwards, and records the client's decision.
5. When the client says yes, the admin starts the proposed session and enters the agreed hours and amount. Starting it records a 30-day period and blocks that tutor from applying to another client while the session is active.
6. Admin coordinates payment to the tutor, marks tutor paid, and records any refund amount and cancellation reason if a session is cancelled.

## Important limitations before public hosting
This is a usable prototype/starter, not a fully audited production payment platform. Before accepting real users or money (demo payment success must be replaced with verified provider integrations):
- Replace the simulated-success payment route with a verified official payment provider integration before accepting real money. For Kenya, configure M-Pesa Daraja credentials and a public HTTPS callback URL, and integrate Airtel Money only through its official supported service if required. Review callback security, request validation, idempotency and production hardening before launch.
- Configure HTTPS, a strong `SECRET_KEY`, strong unique admin credentials, database backups, and production hosting.
- Add password reset by verified email, email/phone verification if required, rate limiting, CSRF protection, audit logs, privacy/terms pages, and account deletion controls.
- Define a clear payment, cancellation, tutor-compensation, and refund policy. The current settlement controls record admin actions; they do not transfer money or issue refunds.
- Add proper timezone handling and scheduled session expiry if you need sessions to close automatically at exactly 30 days. The starter records the 30-day end date, but an admin should currently mark a session completed/cancelled.
- Review local legal, tax, safeguarding and privacy obligations for a service coordinating paid lessons.

## Payment demo mode and future live integration

The current version intentionally bypasses all provider requests. Submitting the activation form records a **simulated successful payment** and unlocks the payment gate so you can test the website workflow. No money is collected, and no M-Pesa STK Push or Airtel Money request is sent.

The activation fee is fixed at KSh 500 because this version serves Kenya only.

Before going live, replace the demo route with an official, verified Kenya payment integration and unlock accounts only after provider confirmation. Do not use simulated payments on a public production site.

## Database
The SQLite database file `swahilibridge.db` is created automatically beside `app.py` on first launch. Back it up before replacing the project or moving hosting.


## Latest admin and tutor workflow updates
- Admin client profiles now have a country dropdown with a broad list of English-speaking countries.
- Use **Change admin password** in the admin control room to update the administrator password.
- Save client details, confirm the profile, record/verify payment, and remove draft status before selecting **Make visible**. Only then can tutors see the client.
- Tutor applications collect teaching experience, teaching approach, availability, and a message. The application goes to the admin for review; use the application controls to forward it, record the client's decision, and coordinate the introduction.
- Client login credentials remain available for clients who will sign in. The client password field is not the admin password.


### Account and application safeguards
- A tutor can apply to each client only once. After applying, the card shows the application status and a link to My Applications instead of another Apply button.
- Members can permanently delete their own account from My Profile. Associated messages, applications, payment records, and lesson-session records for that account are removed; other members' accounts are retained. A new registration starts as a new account and applicable account fees/activation rules apply.

## Configure email and secrets (.env)
The ZIP includes both `.env` and `.env.example`. Open `.env` and replace the placeholder values with your own `SECRET_KEY`, `ADMIN_PASSWORD`, and Brevo SMTP details. The included `.env` contains placeholders only; your actual Brevo credentials are not included.

- Get `BREVO_SMTP_LOGIN` and `BREVO_SMTP_KEY` from Brevo's **Settings → SMTP & API → SMTP** section. Use the SMTP key, not an API key or account password.
- `BREVO_SENDER_EMAIL` must be a sender address verified in Brevo.
- Save `.env` before starting/restarting the app. The app loads `.env` from the project folder when `python-dotenv` is installed (it is listed in `requirements.txt`).
- Never send your completed `.env` file to anyone or commit it to source control.
- `ADMIN_PASSWORD` is used when the initial admin account is created; changing it later does not automatically change an existing admin account's database password.


Inbox policy update: tutors and learners can message each other only after an administrator creates a lesson assignment. Member accounts cannot message the administrator directly through Inbox; the administrator can still message any member.

## Tutor withdrawal request updates
- Withdrawal requests now ask for the amount (USD) and payout phone number only; no hours-taught field is shown.
- The USD amount displays an estimated KES equivalent using `USD_KES_RATE` (defaults to `130`). Set `USD_KES_RATE=your_current_rate` in `.env` to update the estimate. This is an estimate, not a live FX quote.
- When a tutor submits a request, the app saves it as pending and emails a 4-digit verification code. The code expires after 30 minutes. The tutor must verify it on the My Earnings & Withdrawals page before the administrator can mark the request paid.
- When the administrator marks a verified request as paid, the tutor receives a thank-you confirmation email.
- Automatic emails require valid Brevo SMTP settings in `.env` (`BREVO_SMTP_HOST`, `BREVO_SMTP_PORT`, `BREVO_SMTP_LOGIN`, `BREVO_SMTP_KEY`, and `BREVO_SENDER_EMAIL`). Never share these credentials.
- Withdrawal requests remain available on Fridays between 2:00 PM and 10:00 PM East Africa Time, matching the existing project rules.


## Admin-configurable withdrawal schedule

Sign in to the admin console and open **Withdrawal window schedule** above the withdrawal requests table. Select any weekdays, choose opening and closing times in East Africa Time (UTC+3), and save. Uncheck **Enable scheduled withdrawals** to pause requests. The tutor page and server-side checks use the saved schedule. Default remains Tuesday and Friday, 2:00 PM–10:00 PM EAT until changed.


## Safaricom M-Pesa STK Push

The activation form sends a real Daraja STK Push request when configured. It creates a pending payment record first and only marks it paid after a successful, amount-and-phone-validated Safaricom callback. Configure credentials and a public HTTPS callback using `MPESA_STK_SETUP.txt`. Keep `.env` private; the example configuration is in `.env.example`. Airtel Money is not integrated in this build.
