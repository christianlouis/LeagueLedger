# Social Login Setup

This guide provides instructions for setting up various social login providers for LeagueLedger.

## Table of Contents
- [How accounts are linked](#how-accounts-are-linked)
- [Google OAuth Setup](#google-oauth-setup)
- [Sign in with Apple Setup](#sign-in-with-apple-setup)
- [Facebook Login Setup](#facebook-login-setup) 
- [GitHub OAuth Setup](#github-oauth-setup)
- [LinkedIn OAuth Setup](#linkedin-oauth-setup)
- [Microsoft OAuth Setup](#microsoft-oauth-setup)
- [Discord OAuth Setup](#discord-oauth-setup)
- [NetID OAuth Setup](#netid-oauth-setup)

## How accounts are linked

A provider login is matched to an account by the provider's subject id first.
An existing account with the same e-mail is only linked when the provider
confirms the address (`email_verified`). Google and Apple do; Facebook and
Microsoft never count as verified. Admin accounts are never linked to a new
provider by e-mail (see `app/auth/linking.py`). Users who hide their e-mail
with Apple get a `@privaterelay.appleid.com` address and therefore a new,
separate account, unless they connect Apple from their profile first.

**Connected logins (profile page).** A signed-in user can connect further
providers under *Profile > Connected logins* (`POST /auth/connect/{provider}`).
The provider round trip binds its subject id to the session's account; no
e-mail matching is involved, so this also works for admins and for Apple relay
addresses. An identity bound to another account is refused. Connected logins
can be disconnected again; the account's original login stays.

The login page shows a provider button only when all of its variables are set.
`AUTHENTIK_DISPLAY_NAME` relabels the Authentik button (e.g. "Quizmaster login").

## Google OAuth Setup

1. Go to [Google Cloud Console](https://console.cloud.google.com/) and select the project (prod: `leagueledger`)
2. "Google Auth Platform" > "Branding": app name LeagueLedger, support e-mail, logo,
   home page `https://app.leagueledger.net`, privacy policy `https://app.leagueledger.net/privacy`,
   authorised domain `leagueledger.net`
3. "Audience": user type **External**, then **Publish app** (only the scopes
   `openid`, `email` and `profile` are used, so Google needs no verification review)
4. "Clients" > "Create client" > "Web application", name `LeagueLedger web`
5. Authorised redirect URIs:
   ```
   https://app.leagueledger.net/auth/oauth-callback/google
   http://localhost:8000/auth/oauth-callback/google
   ```
6. Copy the Client ID and Client Secret into the environment:
   ```
   GOOGLE_CLIENT_ID=....apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=GOCSPX-...
   ```

LeagueLedger asks only for sign-in scopes and no offline access (no refresh token is stored).

## Sign in with Apple Setup

Needs a paid Apple Developer account (Account Holder or Admin role).
In [Certificates, Identifiers & Profiles](https://developer.apple.com/account/resources/identifiers/list):

1. **App ID** (Identifiers > + > App IDs > App): description `LeagueLedger`,
   bundle id `net.leagueledger.app`, tick the capability **Sign in with Apple**
   (Enable as a primary App ID). Apple requires an App ID even for web-only login.
2. **Services ID** (Identifiers > + > Services IDs): description `LeagueLedger`,
   identifier `net.leagueledger.signin`. This identifier is `APPLE_CLIENT_ID`.
   Tick **Sign in with Apple** > Configure:
   - Primary App ID: the one from step 1
   - Domains and Subdomains: `app.leagueledger.net`
   - Return URLs: `https://app.leagueledger.net/auth/oauth-callback/apple`
3. **Key** (Keys > +): name `LeagueLedger Sign in with Apple`, tick **Sign in with Apple**,
   Configure > primary App ID from step 1. Download `AuthKey_<KEYID>.p8`
   (only possible once). The key id is `APPLE_KEY_ID`, the file content is `APPLE_PRIVATE_KEY`.
4. Your **Team ID** (top right in the developer portal, 10 characters) is `APPLE_TEAM_ID`.

```
APPLE_CLIENT_ID=net.leagueledger.signin
APPLE_TEAM_ID=ABCDE12345
APPLE_KEY_ID=XYZ987WVUT
APPLE_PRIVATE_KEY="-----BEGIN PRIVATE KEY-----\nMIGT...\n-----END PRIVATE KEY-----"
```

`APPLE_PRIVATE_KEY` may contain real line breaks or literal `\n`. The client secret
JWT Apple wants is generated from the key on every login (valid for 5 minutes), so
nothing expires after six months.

Notes:
- Apple does not accept `localhost` or plain `http` return URLs. Test locally with a
  tunnel (e.g. Cloudflare Tunnel) and add that host to the Services ID.
- Apple posts the callback cross-site (`form_post`). `POST /auth/oauth-callback/apple`
  encrypts the fields and redirects to the GET callback so the session cookie
  (`SameSite=Lax`) is available for the state and nonce checks.
- Apple sends the user's name only on the first login. If a user deletes the account
  and signs in again, Apple sends no name; they can set it in their profile.

## Facebook Login Setup

1. Go to [Facebook Developers](https://developers.facebook.com/)
2. Create a new app (choose "Consumer" or "Business" type)
3. Navigate to "Add a Product" > "Facebook Login" > "Web"
4. In Settings > Basic, note your App ID and App Secret
5. In Facebook Login > Settings, add the following OAuth Redirect URI:
   ```
   http://localhost:8000/auth/oauth-callback/facebook
   ```
6. Add to your `.env` file:
   ```
   FACEBOOK_CLIENT_ID=your-app-id
   FACEBOOK_CLIENT_SECRET=your-app-secret
   ```

## GitHub OAuth Setup

### 1. Create a GitHub OAuth App

1. Go to your GitHub account settings
2. Click on "Developer settings" in the left sidebar
3. Click on "OAuth Apps" and then "New OAuth App"
4. Fill out the form:
   - **Application name**: LeagueLedger
   - **Homepage URL**: Your site's URL (e.g. https://leagueledger.com)
   - **Application description**: (Optional) A description of your app
   - **Authorization callback URL**: Your callback URL (e.g. https://leagueledger.com/auth/oauth-callback/github)
5. Click "Register application"
6. You'll receive a Client ID
7. Click "Generate a new client secret" to create your Client Secret
8. Save both the Client ID and Client Secret safely

### 2. Configure Environment Variables

Add the following variables to your `.env` file:

```
GITHUB_CLIENT_ID=your_github_client_id
GITHUB_CLIENT_SECRET=your_github_client_secret
```

### 3. Security Considerations

- **Never commit your Client Secret to version control**
- Store your Client Secret securely in environment variables or a secret management system
- In production, update the callback URL to use your production domain
- Consider implementing additional security measures like CSRF protection

### 4. Testing GitHub Login

After configuration:
1. Ensure the server is running with the environment variables loaded
2. Navigate to the login page
3. Click the "Login with GitHub" button
4. You should be redirected to GitHub's authorization page
5. After authorizing, you should be redirected back to your application and logged in

### 5. Troubleshooting GitHub OAuth

- **Invalid callback URL**: Ensure the callback URL registered in GitHub matches exactly what your application uses
- **Rate limiting**: GitHub has API rate limits that might affect your OAuth flow
- **Scope issues**: If you're not receiving email information, ensure you've requested the `user:email` scope
- **Token refresh**: If tokens expire, implement a refresh flow

## LinkedIn OAuth Setup

1. Go to the [LinkedIn Developer Portal](https://www.linkedin.com/developers/)
2. Click "Create app"
3. Fill in the required app details:
   - App name: "LeagueLedger"
   - LinkedIn Page: Your company's LinkedIn page (or your personal page if needed)
   - App logo: Upload your app logo
   - Legal agreement: Accept the terms
4. Click "Create app"
5. Add the "Sign In with LinkedIn" product to your app
6. Configure OAuth settings:
   - Authorized redirect URLs:
     ```
     http://localhost:8000/auth/oauth-callback/linkedin
     ```
     (Plus your production URL if applicable)
7. Under "OAuth 2.0 settings", note the Client ID and generate a Client Secret
8. Request the appropriate scopes:
   - r_liteprofile (for basic profile information)
   - r_emailaddress (for user email address)
9. Add to your `.env` file:
   ```
   LINKEDIN_CLIENT_ID=your-client-id
   LINKEDIN_CLIENT_SECRET=your-client-secret
   ```

## Microsoft OAuth Setup

1. Go to [Azure Portal](https://portal.azure.com/)
2. Navigate to "App registrations"
3. Click "New registration"
4. Enter a name for your application
5. For "Supported account types," choose an option based on your needs
   (typically "Accounts in any organizational directory and personal Microsoft accounts")
6. Add the following Redirect URI (type: Web):
   ```
   http://localhost:8000/auth/oauth-callback/microsoft
   ```
7. Click "Register"
8. Note the Application (client) ID
9. Create a client secret: Navigate to "Certificates & secrets" > "New client secret"
10. Add to your `.env` file:
    ```
    MICROSOFT_CLIENT_ID=your-client-id
    MICROSOFT_CLIENT_SECRET=your-client-secret
    MICROSOFT_TENANT=common
    ```
    Note: Use `common` for multi-tenant apps, or your specific tenant ID

## Discord OAuth Setup

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications)
2. Click "New Application"
3. Enter a name and click "Create"
4. Go to the "OAuth2" section in the left sidebar
5. Note the Client ID and generate a Client Secret
6. Add the following redirect URL:
   ```
   http://localhost:8000/auth/oauth-callback/discord
   ```
7. In the "OAuth2 URL Generator" section, select the "identify" and "email" scopes
8. Add to your `.env` file:
   ```
   DISCORD_CLIENT_ID=your-client-id
   DISCORD_CLIENT_SECRET=your-client-secret
   ```

## NetID OAuth Setup

### 1. Create a NetID Service

1. Go to the [NetID Developer Zone](https://developer.netid.de/)
2. Create an account or log in with your existing credentials
3. Go to "Services" in the menu and click "Add service"
4. Fill in the required details:
   - **Service domain**: Your site's domain (e.g., leagueledger.com)
   - **URL privacy policy**: Link to your privacy policy
   - **URL terms of usage**: Link to your terms of service
   - Click "Add service"

### 2. Create a NetID Client

1. In your service's detail view, click "Add client"
2. Select the application type:
   - For web application: select "Website"
   - For mobile apps: select "Native / Mobile App (PKCE)"
3. Fill out the required fields:
   - **Name**: "LeagueLedger"
   - **Callback URL**: Your callback URL (e.g., https://leagueledger.com/auth/oauth-callback/netid)
   - **Token signing**: Select "RS256" (recommended)
4. Save the client configuration
5. Note the Client ID and Client Secret

### 3. Configure Environment Variables

Add the following variables to your `.env` file:

```
NETID_CLIENT_ID=your_netid_client_id
NETID_CLIENT_SECRET=your_netid_client_secret
```

### 4. Testing

During development, you'll need to:
1. Add test users to your service in the NetID Developer Zone
2. Use these test users when testing the login functionality
3. Request production approval once your integration is ready

### 5. Requesting Production Approval

When ready for production:
1. Go to your service's details in the NetID Developer Zone
2. Click "Request service release"
3. NetID will review your integration and approve it for production use

### 6. Helpful Resources

- [NetID Technical Documentation](https://developer.netid.de/single-sign-on-integration/technical-details/)
- [NetID Styleguide](https://developer.netid.de/single-sign-on-integration/styleguide/) for button styling requirements