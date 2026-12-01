# Connecting X bookmarks

bookmark-brief works without X: `/bookmark-brief <links>` reads any links against your project. Connecting X lets it pull your bookmarks by itself. It takes about ten minutes the first time.

You need an X account and a few dollars of X API credit. Reading your own bookmarks is billed at X's owned-reads rate, $0.001 per post when this was written. A first import of a year's bookmarks costs cents, and so does a month of daily refreshes.

Start at the step that matches where you are. Running `/bookmark-brief setup` in Claude Code walks you through it and checks each step.

X changes its developer console from time to time. The steps below describe each setting by what it does; if a label differs, look for the setting with that purpose, or show your agent a screenshot.

## 1. Developer account

Go to [console.x.com](https://console.x.com) and sign in with the X account whose bookmarks you want to read.

When asked to describe your use case, you can adapt this:

> A personal productivity tool for my own X account. It reads posts I have saved (bookmarks, and possibly likes) together with the pages they link to, stores them locally, and uses an AI assistant to write private summaries and notes for me, so I can work through what I have saved.
>
> Read-only access to my own account's data. No posting, liking, following or messaging, no access to other users' private data, and no redistribution or public display of X content. The data is not sold, shared or used to train AI models.

Describe what you will actually do. X can suspend apps whose use does not match the description.

## 2. Credits

Under billing, add a small balance ($5 lasts a long time). Without one, API calls fail with HTTP 402.

## 3. The app

Create an app (a name like `bookmark-brief` is fine). The console then shows an API key, API secret and bearer token. bookmark-brief does not use them; store them in your password manager if you like, since they are shown only once.

## 4. User authentication

Open the app's user authentication settings and set:

| Setting | Value |
|---|---|
| App permissions | Read |
| Type of app | Native App (also called a public client) |
| Callback URI / redirect URL | `http://127.0.0.1:8765/callback` |
| Website URL | any valid URL, e.g. your own site or GitHub profile |

Save. The page now shows an **OAuth 2.0 Client ID**. That is the value bookmark-brief needs.

If you chose a confidential client type (Web App, Automated App or Bot), you also get a client secret. That works too: put both in the file in step 5.

## 5. Connect

Create `~/.bookmark-brief/x.env`:

```
X_CLIENT_ID=your-client-id
# X_CLIENT_SECRET=only-for-a-confidential-client
```

```bash
chmod 600 ~/.bookmark-brief/x.env
python3 <path-to-skill>/scripts/x_bookmarks.py setup
```

Your browser opens on X. Approve, and the terminal prints `Logged in as @you`. The login renews itself from then on.

## 6. First import

Run `/bookmark-brief`. It asks how far back to go: posts from the last 12 months, your N most recent bookmarks, or everything X returns (your 800 most recent).

## When something fails

| Symptom | Likely cause |
|---|---|
| `X_CLIENT_ID not set` | `~/.bookmark-brief/x.env` is missing or misspelled |
| Browser shows "Something went wrong" on X | Callback URI in the app differs from `http://127.0.0.1:8765/callback`, or the app type does not match the file (secret given for a native app, or missing for a confidential one) |
| HTTP 401 | Login expired and could not renew: run `setup` again |
| HTTP 402 | No API credit left |
| HTTP 403 | App permissions not set to Read, or user authentication not set up |
| HTTP 429 | Rate limited: the message says when it resets |
