ADMIN PENDING WITHDRAWAL QUEUE FIX
=================================
Updated app.py and templates/admin_dashboard.html.

Important:
- Keep your existing .env file and swahilibridge.db when installing over an existing project.
- This ZIP intentionally does not include .env, to avoid distributing SMTP/password secrets.
- The database in the original project should not be overwritten by an older database copy.
- After copying updated app.py and templates/admin_dashboard.html into the current project, restart Flask.
- Verified requests appear in the dedicated "Pending withdrawal requests" queue only after tutor code verification.
- Admin paid/decline actions now require a verified pending request and are guarded against duplicate processing.
