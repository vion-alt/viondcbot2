SEP = "\n──────────────\n"

HEAD = "vion's bot command list!"

TG_SECTION = """──────────────
TELEGRAM COMMANDS (/)
──────────────
/menu
Show this command list.
──────────────
/login
Add a Discord account with its user token (host as many as you want).
──────────────
/accounts
List all hosted Discord accounts.
──────────────
/logout @username
Stop hosting that account and remove it.
──────────────
/status
Show status of the Telegram bot and every hosted account.
──────────────
/ping
Reply with pong! and the current ping for Telegram and every account.
──────────────
/setdelay <seconds>
Set the reply speed (default 0.1).
──────────────
/add attack <text>
Save a text to the !attack list (run repeatedly).
──────────────
/attacks
Show the saved attack texts.
──────────────
/clear attacks
Delete all saved attack texts.
──────────────
/stopall
Stop every running command.
──────────────
/logs
Link to the log bot (events and errors for your accounts).
──────────────
/restart
Owner only: restart the whole bot. It sends ONLINE when it is back.
──────────────
/stopbot
Owner only: stop the bot completely (sends OFFLINE).
──────────────
/access <userid>
Owner only: give that Telegram user access to the bot (they host their own accounts).
──────────────
/daccess <userid>
Owner only: remove their access and their hosted accounts.
──────────────
/add @username
Give that Discord account access to all ! commands on every account you host.
──────────────
/dis @username
Remove that Discord account's access from every account you host.
"""

IG_SECTION = """──────────────
DISCORD COMMANDS (!)
──────────────
!menu
Show this command list.
──────────────
!swipe <text>
Reply to a message; keeps replying to it with the text until stopped.
──────────────
!swipe1 @username <text>
Reply once to every new message that person sends.
──────────────
!swipe2 <text>
Reply to every new message anyone sends in this channel, until stopped.
──────────────
!sreact <emoji>
React to every new message sent from this account in this channel.
──────────────
!react <emoji>
Reply to someone's message with it; reacts to all their new messages in this channel.
──────────────
!nc <text>
Change this channel's name in a loop: your text plus the hearts one after another, at the chat speed.
──────────────
!nclock <text>
Lock this channel's name; renamed back whenever changed.
──────────────
!attack @username
Reply-swipe that person with the saved attack texts.
──────────────
!kick @username
Remove that person from this server (account needs the Kick Members permission).
──────────────
!stopall
Stop swipes, swipe1, attacks and name locks in THIS channel only.
──────────────
-swipe
Stop the swipe in this channel.
──────────────
-swipe2
Stop swipe2 in this channel.
──────────────
-sreact
Stop self-reacting in this channel.
──────────────
-react [@username]
Stop reacting (reply to their message, or give @username; alone stops all in this channel).
──────────────
-swipe1 [@username]
Stop swipe1 in this channel (for that person, or all).
──────────────
-attack [@username]
Stop attacks in this channel (on that person, or all).
──────────────
-nc
Stop the name changer in this channel.
──────────────
-nclock
Stop the name lock in this channel.
──────────────
!ping
Reply with pong! and the current ping.
──────────────
!status
Show status of the Discord account.
──────────────
!setdelay <seconds>
Set the reply speed for THIS channel only (default 0.1). !setdelay reset goes back to the default.
──────────────
!add @username
Grant admin access (owner only).
──────────────
!dis @username
Remove admin access (owner only).
──────────────
vion's bot"""

MENU = HEAD + "\n\n" + TG_SECTION + SEP + IG_SECTION
IG_MENU = HEAD + "\n" + SEP + IG_SECTION


def quote_parts(text, limit=None):
    """Turn a text into blockquote lines (the Discord message box) and split it so no part can
    reach the Discord message limit. Never splits a line."""
    import config
    limit = limit or config.BOX_LIMIT
    out, cur, size = [], [], 0
    for block in text.split(SEP):
        for line in block.strip("\n").split("\n"):
            while len(line) + 3 > limit:            # one absurdly long line: hard-cut it
                if cur:
                    out.append("\n".join(cur))
                    cur, size = [], 0
                out.append("> " + line[:limit - 3])
                line = line[limit - 3:]
            need = len(line) + 3
            if cur and size + need > limit:
                out.append("\n".join(cur))
                cur, size = [], 0
            cur.append("> " + line if line else ">")
            size += need
        cur.append(">")
        size += 2
    if cur:
        out.append("\n".join(cur))
    return [p for p in out if p.strip("> \n")]