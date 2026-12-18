# Microsoft Graph permission matrix and admin-consent checklist

This page is for the Microsoft 365, Exchange and Teams admins. It lists every permission the AI Chief of Staff app requests, why it needs it, and how access is limited to the CEO.

> **Principle:** delegated permissions are for actions taken *as* the CEO. Application permissions are for background sync, and each one is **scoped to the CEO's mailbox or user only**. The app never holds tenant-wide mailbox access.

## 1. App registration

| Setting | Value |
|---|---|
| Name | AI Chief of Staff |
| Supported account types | Single tenant |
| Platform | Web |
| Redirect URI | `https://<PUBLIC_BASE_URL>/api/v1/auth/callback` |
| Credential | **Certificate** (staging and production). A client secret is acceptable only in the sandbox tenant. |
| Front-channel logout | not used |
| Implicit grant | **off** |

## 2. Permissions by phase

### Delegated (requested at CEO sign-in)

| Permission | Phase | Why |
|---|---|---|
| `User.Read` | 0 | Sign-in, profile |
| `offline_access` | 0 | Refresh tokens, so actions work while the CEO is away. MSAL adds this automatically. |
| `Mail.ReadWrite` | 4 | Create drafts in the CEO's mailbox |
| `Mail.Send` | 4 | Send approved emails as the CEO |
| `Calendars.ReadWrite` | 4 | Propose, accept and create meetings (after approval) |
| `Chat.ReadWrite`, `ChatMessage.Send` | 4 | Post approved Teams messages |
| `Calendars.Read.Shared` | 4 | `findMeetingTimes` (free/busy of attendees) |
| `Team.ReadBasic.All`, `Channel.ReadBasic.All` | 2 | List teams and channels for the opt-in screen |
| `OnlineMeetings.Read` | 2 | Resolve online-meeting IDs for the CEO's meetings |
| `People.Read`, `User.ReadBasic.All` | 1 | Entity resolution (who is who) |

### Application (background sync, no user present)

| Permission | Phase | Scoped by | Why |
|---|---|---|---|
| `User.Read.All` | 0 | — (directory read) | Resolve internal people; Phase 0 connectivity check |
| `Mail.Read` | 1 | **Exchange RBAC for Applications** (CEO mailbox only) | Mail ingestion, delta sync, webhooks |
| `Calendars.Read` | 1 | **Exchange RBAC for Applications** (CEO mailbox only) | Calendar ingestion |
| `Chat.Read.All` | 2 | **Protected API**: needs Microsoft approval; may be metered | CEO's chats (delta and webhooks) |
| `ChannelMessage.Read.All` | 2 | Protected API; the app filters to opted-in channels | Channel messages |
| `OnlineMeetings.Read.All` | 2 | **Teams application access policy** (CEO only) | Meeting lookup |
| `OnlineMeetingTranscript.Read.All` | 2 | **Teams application access policy** (CEO only) | Meeting transcripts |
| `CallRecords.Read.All` | 2 | Tenant-wide; the app filters to the CEO during processing | Call metadata |
| `Presence.Read.All` | 6 | Tenant-wide read of Teams presence; the app reads only signed-in users' own presence, at most every 10 s each | Browser call recording: start recording when Teams shows the person "In a call" (`GET /users/{id}/presence`) |

## 3. Scoping application mail and calendar access to the CEO only

Use **RBAC for Applications in Exchange Online**.

> ⚠️ Exchange RBAC grants and Entra admin-consented application permissions are **additive**. Do **not** grant `Mail.Read` or `Calendars.Read` *application* permissions in Entra. Grant them only through Exchange RBAC, or the app gets tenant-wide access.

```powershell
Connect-ExchangeOnline

# 1. Link the app's service principal into Exchange
New-ServicePrincipal -AppId <APP_CLIENT_ID> -ObjectId <ENTERPRISE_APP_OBJECT_ID> -DisplayName "AI Chief of Staff"

# 2. Scope = the CEO's mailbox (later: a mail-enabled group of executives)
New-ManagementScope -Name "CoS-Executives" -RecipientRestrictionFilter "PrimarySmtpAddress -eq 'ceo@contoso.com'"

# 3. Grant read roles within that scope only
New-ManagementRoleAssignment -App <APP_CLIENT_ID> -Role "Application Mail.Read"      -CustomResourceScope "CoS-Executives"
New-ManagementRoleAssignment -App <APP_CLIENT_ID> -Role "Application Calendars.Read" -CustomResourceScope "CoS-Executives"

# 4. Verify: should be InScope for the CEO and NotInScope for anyone else
Test-ServicePrincipalAuthorization -Identity <APP_CLIENT_ID> -Resource ceo@contoso.com
Test-ServicePrincipalAuthorization -Identity <APP_CLIENT_ID> -Resource someone.else@contoso.com
```

## 4. Teams application access policy (meetings and transcripts)

```powershell
Connect-MicrosoftTeams
New-CsApplicationAccessPolicy -Identity "CoS-Meetings" -AppIds "<APP_CLIENT_ID>" -Description "AI Chief of Staff"
Grant-CsApplicationAccessPolicy -PolicyName "CoS-Meetings" -Identity "<CEO_USER_OBJECT_ID>"
```
Policy changes can take up to about 30 minutes to apply. Also make sure **transcription is on** in the CEO's Teams meeting policy.

## 5. Protected Teams APIs

`Chat.Read.All` and `ChannelMessage.Read.All` used with application permissions (and the matching change-notification resources) are *protected APIs*. **Submit Microsoft's protected-API request form in week 1.** Approval takes time, and some uses fall under a metered licensing or payment model, so review the current Graph documentation on Teams API licensing and payment models with procurement.

## 6. Admin-consent checklist

- [ ] App registered in the **sandbox tenant**; certificate uploaded
- [ ] Redirect URI registered for the dev-tunnel URL and for staging
- [ ] Delegated permissions for Phase 0 consented (`User.Read`)
- [ ] `User.Read.All` (application) consented
- [ ] Exchange RBAC scope and role assignments created; `Test-ServicePrincipalAuthorization` checked
- [ ] Teams application access policy granted to the CEO
- [ ] Protected-API request submitted (date and reference number: ____)
- [ ] Conditional Access: MFA enforced for the dashboard users; the app's sign-in logs are monitored
- [ ] Production tenant: repeat all of the above after security review
