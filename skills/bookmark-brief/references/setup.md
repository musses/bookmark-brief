# Setup mode

Run this when the user asks to set up bookmark-brief, or offers to after "not set up". Adapt to the user: check what already exists before asking, ask one thing at a time, and skip what they already have.

1. Run `python3 -I "<this skill's base directory>/scripts/x_bookmarks.py" status` and read `configured`, `logged_in_as` and `first_import_done`.
2. Tell the user it already works without X: `/bookmark-brief <links>` reads any links against the project. X adds automatic bookmark pulls and needs a developer app and a few dollars of API credit.
3. If they want X, find where they are and start from there, following [x-setup.md](x-setup.md) in this folder. It has the console steps, the exact values to enter, and a use-case description they can paste:
   - no X developer account yet → sign-up
   - developer account, no app → create the app and set up user authentication
   - an app → its OAuth 2.0 Client ID, and whether it is a public (native) or confidential client
4. When they have the Client ID, run `x_bookmarks.py configure --client-id <id>`. It checks the value and writes `x.env` with private permissions. For a confidential client, have the user run `x_bookmarks.py configure --client-id <id> --secret-from-stdin` in their own terminal and paste the secret at the hidden prompt: secrets and tokens never go through chat or a command line. Then have them run `x_bookmarks.py setup` in their terminal (it opens a browser login and waits).
5. If the console looks different from what x-setup.md describes, ask for a screenshot and work from it.
6. Confirm with `status`, then continue with the first import.
