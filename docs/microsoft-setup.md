# Calendar access: one-time Microsoft setup

Optional: without a calendar, set `source = "none"` under `[calendar]` and skip this page (see "No calendar" in the README). About 15 minutes of your own time. **Expect to need your IT desk once.** Microsoft's current default policy does not let users approve calendar permissions for an app by themselves, and many organizations also restrict who may register an app. The note at the end of this page is what to send them.

Written from Microsoft's documentation, read and re-checked on 2026-11-30. It has not been run against a real tenant yet, so a button label may differ from what you see.

znote reads your calendar through Microsoft Graph with delegated access. Delegated means it acts as you, and only with the one permission that is approved. It needs an "app registration" so Microsoft knows which program is asking. It has no password or secret.

## 1. Register the app

1. Sign in at <https://entra.microsoft.com> with your work or school account. The admin center asks for multifactor sign-in.
2. Go to Entra ID, then App registrations, then **New registration**.
3. Name: anything, for example `znote calendar reader`.
4. Supported account types: open the drop-down and choose **Single tenant only - (your organization's name)**.
5. Select **Register**.

By default every member of an organization can register apps. Many organizations turn that off, and then only people given the "Application Developer" role can. If you cannot open App registrations or cannot create one, send your IT desk the note at the end of this page.

## 2. Add the sign-in address

1. In the new app, open **Authentication** (under Manage).
2. Select **Add Redirect URI** (older screens say **Add a platform**), then the **Mobile and desktop applications** tile. Do not pick Web or Single-page application, because sign-in then fails at the last step.
3. As a custom redirect URI enter `http://localhost` exactly like that, with no port, no path and no trailing slash, then select **Configure**. Microsoft ignores the port when it matches a localhost address, and znote picks a free one each time.

## 3. List the permission

Open **API permissions**, select **Add a permission**, then **Microsoft Graph**, then **Delegated permissions**, and add `Calendars.ReadBasic`. Leave the `User.Read` entry that Microsoft added. znote asks for the permission when you sign in, but an administrator can only approve permissions that are listed here.

## 4. Copy the two IDs into the config

From the app's **Overview** page copy the Application (client) ID and the Directory (tenant) ID into `~/.config/znote/config.toml`:

```toml
[graph]
tenant = "the Directory (tenant) ID"
client_id = "the Application (client) ID"
scope = "Calendars.ReadBasic"
```

## 5. Sign in

```
znote auth login
```

Your browser opens Microsoft's sign-in page. Going by Microsoft's documentation, it asks you to approve "Read basic details of your calendars" and "Maintain access to data you have given it access to". The second is what lets znote stay signed in. What you actually see depends on what was approved before and on your organization's settings.

If the page says "Need admin approval" or "Approval required" instead, your organization does not let you approve this yourself. Stop there (Ctrl+C in the terminal) and send the note at the end of this page.

After a successful sign-in:

```
znote upcoming --all
```

lists the coming meetings of the series you follow, and once each, every other recurring series with a meeting you accepted or organize in the coming weeks (tentative ones too, with `follow_tentative = true`). If one organizer has two or more unpinned series with the same title in the calendar window znote reads (a renamed meeting counts by its own title and by its series' title, which znote asks for when no other meeting of that series is in the window), a series you follow by title alone gets no new meetings from either until you pin one, and `upcoming` shows the command for each that has a meeting ahead. Once the other series has left that window, the remaining one is followed again. It joins nothing, records nothing and writes no notes. For followed meetings it says where a Zoom link was found, or that none is visible. With at least one meeting in the window it also prints which of the fields that can hold a link came back filled.

If the browser route is blocked, `znote auth login --device` prints a short code to type at a Microsoft page instead. That route needs the app's "Allow public client flows" setting set to Yes (Authentication, Advanced settings). Microsoft recommends that organizations block it, and many do.

Other things an organization can require: a managed ("compliant") device, which on Linux is only possible on Ubuntu, and a new sign-in every so often.

## Which permission, and why

| Permission | What it reads | Needs an admin? |
|---|---|---|
| `Calendars.ReadBasic` | Events "except for properties such as body, attachments, and extensions" | Often yes. See below |
| `Calendars.Read` | Events including the invite text | Often yes. See below |

Microsoft's permission reference lists both as not requiring an administrator. In practice the consent policy that Microsoft now applies by default ("Let Microsoft manage your consent settings") does not let users approve calendar or mail permissions themselves, and many organizations are stricter still.

Start with `Calendars.ReadBasic`. Zoom's Outlook add-in writes the link into the invite text, and often into the location and into the field behind Outlook's Join button. Microsoft does not say which of these `Calendars.ReadBasic` shows an app, beyond "not the invite text", so `znote upcoming` reports what it found.

znote works without seeing the link, because it matches files to meetings by time. If you want the link detected anyway and `upcoming` says "Zoom link: not visible", list `Calendars.Read` under API permissions as well, change `scope` to `"Calendars.Read"`, and run `znote auth login` again. That needs the same approval a second time.

## What is stored, and how to undo it

- One refresh token, by default in `~/.local/state/znote/graph_token.json`, readable only by you. Microsoft issues a new one each time it is used. Unused, it lasts 90 days. Your organization can make it end sooner (a sign-in frequency rule, a password change), and then you run `znote auth login` again.
- No password. For the meetings of the series you follow, and only those, znote's state folder holds the title, time, organizer, whether you accepted, an ID built from Outlook's series ID and the original start time, and the name of the field that held the Zoom link (not the link). Your notes carry the title, time and organizer.
- To end the access: `znote auth logout` deletes the saved token from this computer. Then delete the app registration in the Entra admin center (App registrations, your app, Overview, Delete). Deleting the registration is what ends the access on Microsoft's side. If IT registered the app for you, ask them to delete it. Your notes and znote's state folder (by default `~/.local/state/znote`) stay until you delete them, also for a series you no longer follow.

`login_base` and `api_base` under `[graph]` exist for tests against a stand-in server. znote sends the sign-in and its token to whatever HTTPS address they name (plain HTTP only to this computer), so leave them out of a real config.

## Note for your IT desk

> I would like to use a small read-only calendar tool on my own computer. It needs a single-tenant app registration: public client (no secret), platform "Mobile and desktop applications", redirect URI `http://localhost`, and one delegated Microsoft Graph permission, `Calendars.ReadBasic` (read-only, my own calendar, no invite text), plus `offline_access`. Over the network the tool talks to Microsoft only. What it reads, and the meeting text it summarizes with a model on my computer, stays on my computer and in my own notes. Any one of these would work: (1) let me register it and approve the permission myself, for example with the Application Developer role, (2) approve the admin consent request for the app I registered, or (3) register it for me, add `Calendars.ReadBasic` under API permissions, grant consent (for my account only is enough), and send me the Application (client) ID and Directory (tenant) ID.
