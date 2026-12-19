# Household dashboard

The Streamlit entry point authenticates household members before fetching any private files. Keep the existing accounts table in Streamlit Secrets. Add a separate `[github]` table with `repository` set to the private owner/repository and `token` set to a fine-grained token for that repository with Contents read and write. Never put credentials or household data in this public project.

The private repository's `household-data` branch holds the interface, shared state and weekly catalog. Stale edits are rejected. The planner can use `?weekly=1` on Saturdays and `?backup=1` for private JSON export or initial import. The public code has no store collector or database connection.
