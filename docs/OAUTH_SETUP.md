# Setting up Google Cloud credentials

`gsc-agent-cli` talks straight from your machine to Google's official Search Console API. No tokens are routed through any third-party service—each user authenticates with their own Google Cloud credentials.

You have two options:

- **Option A — OAuth 2.0 (recommended for local use and agents):** sign in through your browser with your regular Google account and access every property you already have in Search Console.
- **Option B — Service Account (recommended for servers and CI/CD):** headless authentication with a JSON key file, no browser required.

---

## Option A: Create your own `client_secret.json` (OAuth 2.0)

This is free, takes about two minutes, and you only have to do it once.

### 1. Create a Google Cloud project
1. Open [Google Cloud Console](https://console.cloud.google.com/).
2. Open the project picker in the top-left bar, click **New Project**, name it something like `gsc-cli-personal`, and create it.

### 2. Enable the Search Console API
1. Go to **APIs & Services → Library** (or open [Google Search Console API](https://console.cloud.google.com/apis/library/searchconsole.googleapis.com) directly).
2. Search for **Google Search Console API**.
3. Click **Enable**.

![Enable Google Search Console API in Google Cloud](images/01-enable-api.png)

### 3. Configure the OAuth consent screen & test users
1. Open **Google Auth Platform → Overview** (click **Get started** if you have not configured it on this project yet).
2. Complete the 4-step **Project configuration** wizard:
   - **App Information:** enter an app name (for example `gsc-agent-cli`) and your support email.
   - **Audience:** choose **External** (for personal Gmail accounts) or **Internal** (for Google Workspace orgs).
   - **Contact Information:** enter your email address.
   - **Finish:** accept the policy and click **Create**.

![Google Auth Platform initial project configuration](images/02-oauth-consent-setup.png)

3. Next, go to **Google Auth Platform → Audience**, scroll to **Test users**, and click **+ Add users**. Add your own Google account email—plus any other Google accounts you plan to use via `--profile`.

![Add your Google account under Test users in Google Auth Platform Audience](images/03-audience-test-users.png)

> **Heads-up on Testing vs. Production mode:** Keeping your personal project in **Testing** mode means you do not have to go through Google's OAuth app verification review, with one catch: Google expires refresh tokens after 7 days, so you will occasionally re-run `gsc auth login`. If you want long-lived tokens on a personal project, you can switch to **Production** mode (Google will show an "unverified app" warning screen on login; click *Advanced → Go to...* since you own the app).

### 4. Create a Desktop OAuth client
1. Go to **Google Auth Platform → Clients** (or **APIs & Services → Credentials**).
2. Click **+ Create client** (or **+ Create Credentials → OAuth client ID**).
3. Set **Application type** to **Desktop app**.
4. Give it a name (e.g. `gsc-agent-cli`) and click **Create**.
5. In the confirmation dialog (or later from the client row's download icon), click **Download JSON**—usually saved as `client_secret_....json`.

![Create Desktop app OAuth client ID in Google Auth Platform](images/04-create-oauth-client.png)

### 5. Sign in with `gsc`

```bash
gsc auth login --client-secrets /path/to/client_secret.json --pretty
```

`gsc-agent-cli` copies the file into your local profile directory, opens your browser to approve the `webmasters.readonly` scope, saves your token, and checks that `sites.list` works.

From then on, you do not need to pass `--client-secrets` again:

```bash
gsc sites --pretty
```

To add a second Google account using the same Google Cloud OAuth client (just make sure that email is also listed as a test user if your app is in Testing mode):

```bash
gsc auth login --profile work --pretty
```

---

## Option B: Use a Service Account (headless / CI)

1. In [Google Cloud Console](https://console.cloud.google.com/) (with **Google Search Console API** enabled), open **IAM & Admin → Service Accounts**.
2. Create a Service Account (e.g. `gsc-readonly`) and generate a JSON key under **Keys → Add key → Create new key → JSON**.
3. Copy the Service Account's `client_email` (`...@<project>.iam.gserviceaccount.com`).
4. In [Google Search Console](https://search.google.com/search-console), open each property you want to query, go to **Settings → Users and permissions → Add user**, and add that email with **Restricted** (or **Full**) access.
5. Configure it in `gsc-cli`:

```bash
gsc auth service-account --key-file /path/to/service-account.json --profile ci --pretty
```

Or use it transiently via an environment variable:

```bash
export GSC_SERVICE_ACCOUNT=/path/to/service-account.json
gsc sites --pretty
```

---

## Common questions

### Should I ever commit `client_secret.json`, `token.json`, or a Service Account key?
**No.** Keep all credential files out of version control and private to your machine.

### I get HTTP `403` when querying a property
Run `gsc sites --pretty` to confirm the authenticated account actually has access to that property—and check whether it is registered as `sc-domain:example.com` or `https://www.example.com/`.

### I am on a remote machine without a local browser
Run:
```bash
gsc auth login --client-secrets ./client_secret.json --no-browser --port 8085
```
Or use a **Service Account** (Option B).
