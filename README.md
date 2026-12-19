# Household dashboard

Public Streamlit entry point for a password-protected dashboard. The server checks a signed session before reading the private interface, application data, or saved state from Postgres. Configure the connection and household accounts in Streamlit's app secrets.

The optional `?weekly=1` view uses the same household sign-in. It only opens for the planner on Saturdays. It shows the status of the upcoming week, allows a single pending handoff to be claimed, and accepts the corresponding observations only from that session. It cannot create or reset a visit, change a plan, or publish a catalog. The private worker reconciles the observations before publication. Keep the session open until staging succeeds.
