# Connecting your Google account

TagLinc GA4 MCP uses **your own** Google credentials. Nothing is sent to TagLinc.
Credentials are stored in your operating system's keyring (macOS Keychain, Windows
Credential Manager, Linux Secret Service) and never appear in MCP client config files,
logs or tool output.

You can connect a profile in one of three ways:

| Method | Best for | Command |
|---|---|---|
| OAuth "Desktop app" client (recommended) | Individuals and agencies using their own Google login | `taglinc-ga4-mcp auth login --client-secrets client_secret.json` |
| Application Default Credentials (ADC) | People who already use `gcloud` | `taglinc-ga4-mcp auth login --adc` |
| Service account | Servers and automation | `taglinc-ga4-mcp auth login --service-account key.json` |

## 1. OAuth Desktop client (recommended)

All of this is free and needs no billing account.

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create a project, or pick
   an existing one.
2. Enable the **Google Analytics Data API** and the **Google Analytics Admin API**
   (APIs & Services → Library).
3. Configure the **OAuth consent screen** (Google Auth Platform → Branding / Audience):
   - User type: *External* (or *Internal* for Google Workspace organisations).
   - Add yourself as a test user while you set it up.
   - **Publish the app ("In production") before relying on it.** While an app is in
     *Testing* status, Google expires refresh tokens after **7 days**. After publishing, run
     `auth login` again, because tokens issued during Testing keep the 7-day limit. You'll see
     an "unverified app" warning on your own app's consent screen; that's expected for a
     personal client.
4. Create credentials → **OAuth client ID** → application type **Desktop app**. Download the
   JSON file. A "Web application" client won't work, and the CLI will tell you so.
5. Log in:

   ```bash
   taglinc-ga4-mcp auth login --client-secrets ~/Downloads/client_secret_XXXX.json
   ```

   Your browser opens Google's consent page. The CLI listens on `http://127.0.0.1:<random port>`
   for the redirect and uses PKCE and a `state` check. Leave every requested permission
   ticked.

You can delete the downloaded JSON afterwards; the client ID and secret are kept in your
keyring with the refresh token.

### Permissions (scopes)

| Enabled tool groups (`TAGLINC_GA4_CAPABILITIES`) | Scope requested |
|---|---|
| `read,analyze` (default) | `analytics.readonly` |
| plus `create`, `update` or `delete` | `analytics.readonly` + `analytics.edit` |

If you enable write groups later, `auth status` shows `needs_reauth`. Run `auth login` again to
grant the extra scope.

## 2. Application Default Credentials

```bash
gcloud auth application-default login \
  --scopes=https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/cloud-platform
taglinc-ga4-mcp auth login --adc
```

Only a marker is stored; credentials stay where `gcloud` keeps them. To revoke, run
`gcloud auth application-default revoke`.

## 3. Service account

1. Create a service account in Google Cloud and download a JSON key. Keep it private:
   `chmod 600 key.json`.
2. In GA4 Admin → Property access management, add the service account's email as a
   **Viewer** (or **Editor** if you enable write groups).
3. Run `taglinc-ga4-mcp auth login --service-account /path/to/key.json`.

Only the key file's path and email are stored. If you move the key file, log in again.

## Multiple accounts (profiles)

Every command accepts `--profile NAME`. MCP clients pick a profile with the
`TAGLINC_GA4_PROFILE` environment variable in their server config.

```bash
taglinc-ga4-mcp --profile client-a auth login --client-secrets client_secret.json
taglinc-ga4-mcp auth list
```

## Checking and removing access

```bash
taglinc-ga4-mcp auth status --online   # refreshes once against Google
taglinc-ga4-mcp doctor --online
taglinc-ga4-mcp auth logout            # delete from this machine only
taglinc-ga4-mcp auth revoke            # revoke at Google, then delete locally (asks first)
```

You can also remove access at any time at <https://myaccount.google.com/permissions>.

## Machines without a keyring

Headless Linux servers often have no Secret Service. There you can opt in to an owner-only
file store:

```bash
export TAGLINC_GA4_CREDENTIAL_STORE=file
```

Credentials are then written to `<config dir>/credentials/<profile>.json` with mode `0600`,
inside a `0700` directory. Anyone with access to your user account can read them, so prefer the
keyring wherever one is available. On Windows, file permissions aren't restricted by this
tool. Use the keyring (Credential Manager) there.

The config directory defaults to your platform's user config folder. Override it with
`TAGLINC_GA4_CONFIG_DIR`.
