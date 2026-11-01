APPLICATION COORDINATION FIX

This update is based on the uploaded JamboClass project and preserves its SQLite database and the accounts contained in that uploaded database.

Changes:
- Tutor applications are redirected to My Applications after submission.
- A tutor's own applied-to clients are hidden from Available Learners; other tutors can still apply to those clients.
- Tutors can cancel pending or forwarded applications. Cancellation deletes that unprocessed application record so it disappears from the admin coordination table.
- The admin Application Coordination table checks for new or removed application IDs every 3 seconds. New requests trigger a refresh; cancelled requests disappear without a manual refresh.
- The cancellation endpoint verifies that the logged-in tutor owns the application.

Install by backing up your current project, then copying the updated files into the project. Keep your existing .env file. The included swahilibridge.db is the database from the uploaded ZIP; if you have registered additional accounts since creating that ZIP, keep your newer local database instead of replacing it.
