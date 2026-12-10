# Troubleshooting

Start with:

```bash
taglinc-ga4-mcp doctor --online
```

## "invalid_grant" / access stops working after about a week

Your OAuth consent screen is probably still in **Testing** status. Google expires refresh tokens
from such apps after 7 days. Publish the app ("In production") in Google Cloud Console, wait a
few minutes, then run `taglinc-ga4-mcp auth login` again. The same error appears if you revoked
access at <https://myaccount.google.com/permissions> or changed your password.

If the **Publish app** button is disabled for your project, use
[Application Default Credentials](oauth-setup.md#2-application-default-credentials) or a
[service account](oauth-setup.md#3-service-account) instead.

## "This is a 'Web application' OAuth client"

Create a new OAuth client of type **Desktop app** and use its JSON file. Web clients don't
allow the local loopback redirect this tool uses.

## "Some permissions were not granted"

Google lets you untick individual permissions on the consent page. Run `auth login` again and
leave everything ticked.

## "The OS keyring is unavailable"

On Linux, install and unlock a Secret Service provider (GNOME Keyring or KWallet). On a
headless server, opt in to the file store (`TAGLINC_GA4_CREDENTIAL_STORE=file`); see
[oauth-setup.md](oauth-setup.md#machines-without-a-keyring).

## Sign-in page doesn't open / "Google sign-in did not complete"

- Use `--no-browser` and open the printed URL yourself. The browser must run on the **same
  machine**, because Google redirects to `127.0.0.1`.
- Sign-in times out after 5 minutes. Run the command again.
- A firewall that blocks connections to `127.0.0.1` will also break the redirect.

## macOS asks whether Python may access the local network

When no Application Default Credentials are configured, Google's auth library checks whether
it's running on Google Cloud by contacting the cloud metadata address. macOS may ask whether
to allow Python to find devices on your local network. TagLinc GA4 MCP works the same whichever
you choose.

## Service account: "Service account key file is missing"

The key file was moved or deleted after login. Put it back, or log in again with its new path.
