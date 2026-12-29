# Send requests from Slack, tickets and meeting notes

The browser is one way in. Phase 2 adds two more: a Slack command, and a JSON endpoint that any ticket system, meeting-notes tool or script can call. Every request lands in the same queue and goes through the same plan, approval, build and harness report.

Each intake is off until you set its environment variables before `factory serve`.

## Slack

People type `/factory` in a channel. The factory posts the plan back to that channel with **Approve** and **Reject** buttons, and posts the result in the same thread when the build ends.

```
/factory Expense totals :: Show totals for each category and the entries between two days.
```

The part before `::` is the title. Without `::`, the first line is the title and the rest is the description.

### Set it up

Slack has to reach the factory over HTTPS, so run it behind your own proxy or tunnel with a public address. Then create a Slack app from this manifest (api.slack.com/apps, Create New App, From a manifest). Replace `https://factory.example.com` with your address.

```yaml
display_information:
  name: Software Factory
features:
  bot_user:
    display_name: factory
  slash_commands:
    - command: /factory
      url: https://factory.example.com/integrations/slack/commands
      description: Ask the factory to build something
      usage_hint: "Title :: what it should do"
oauth_config:
  scopes:
    bot:
      - commands
      - chat:write
settings:
  interactivity:
    is_enabled: true
    request_url: https://factory.example.com/integrations/slack/actions
```

Install the app in your workspace, invite the bot to the channels that will use it, and start the factory:

```
export SLACK_SIGNING_SECRET=...      # Basic Information, App Credentials
export SLACK_BOT_TOKEN=xoxb-...      # OAuth & Permissions
export SLACK_APPROVERS=U012AB3CD,U045EF6GH   # optional: Slack user ids that may approve
export FACTORY_BASE_URL=https://factory.example.com
factory serve --project /path/to/your/repo --host 0.0.0.0
```

- Every call from Slack is checked with the signing secret, and a call older than five minutes is refused.
- With `SLACK_APPROVERS` set, only those people can approve or reject. Anyone else who presses a button is told so, and the plan keeps waiting. Without it, anyone in the channel can decide.
- Without `SLACK_BOT_TOKEN`, requests still come in, but nothing is posted back.

## JSON: tickets, meeting notes and scripts

```
export FACTORY_API_TOKEN=a-long-random-string
```

```
curl -X POST https://factory.example.com/api/requests \
  -H "Authorization: Bearer $FACTORY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title": "Export to CSV", "body": "From ticket OPS-12: ...", "source": "jira", "requester": "ops"}'
```

The answer is `201` with the request's id and page. `title` and `body` are required. `source` and `requester` show on the request page, so people can see where it came from.

Most ticket systems can call this from an automation rule, for example when a ticket gets a `factory` label. A meeting-notes tool can send its action items the same way.

## Not here yet

Microsoft Teams, WhatsApp, and native Jira, Linear and GitHub Issues apps that post the result back to the ticket. The JSON endpoint covers the way in for all of them today.
