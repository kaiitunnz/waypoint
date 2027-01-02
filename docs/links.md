# Linked servers

Link two Waypoint servers and the agents on one can work with the sessions of the other: list them, read their conversations, send them messages and reopen ended ones. An agent always talks to its own server, which calls the other one.

## Link two servers

Sign the app in to both servers. In Settings → Linked servers of one of them, choose the other and press Link servers.

A link has two directions, each on or off by itself and both on at first. A direction that is on lets the agents of one server list the other's sessions and send them messages, and has two more switches, both on at first:

- **Read conversations.**
- **Reopen sessions:** a message to a session that has ended reopens it.

The server whose sessions these concern stores and enforces them, so changing them takes a sign-in there.

Each server that calls the other needs an address it can reach it at. The app asks for one where the address it uses itself does not work.

Both `http://` and `https://` addresses work. A server calling over https checks the certificate against its system trust store (`SSL_CERT_FILE` names another), and a link made over https never falls back to http.

A link stores the other server's id, so it survives a rename. Two linked servers cannot share a name: rename one first. A server that runs a version without links cannot be linked.

## Change and remove

The directions, what each allows and each address can be changed at any time. Either server can remove one way or the whole link: it stops there at once, and messages from the removed way that still wait are dropped. The other server is told, and hears of it later where it does not answer.

Links are made, changed and removed in the app. The CLI's sign-in, which agents hold, is refused.

## What an agent can do

```bash
waypoint servers list                       # the links, and which way each runs
waypoint sessions list --server <server>
waypoint sessions show <id>@<server>
waypoint sessions output <id>@<server>      # or `events`; needs reading
waypoint sessions send <id>@<server> "text"   # reopens an ended one where allowed
```

A bare session id always means the agent's own server.

A link allows nothing else: no starting a new session, no deleting, terminating or interrupting one, no settings, approvals, answers or shell commands, no files, inbox, board, schedules, context watch or assistant, and no reaching a third server. Only sessions Waypoint launched or imported are visible, so the assistant, one-off sessions and attached tmux terminals are not.

Of a session, a link sees its id, title, agent, interface, status, folder, repository, branch, model, times, Focus, the session that spawned it and its tags, and with reading, its conversation.

## Messages

The receiving server writes who a message is from, ahead of the text:

```
[wp-msg from=<id>@<server> reply-to=<id>@<server>]
```

- `reply-to` asks for an answer. A first message carries it and an answer does not; `--reply` or `--no-reply` decides otherwise. It is left out where the receiving server has no way back.
- The text is delivered as text: it never runs a `!` or `/` command, and control characters are dropped.
- The message is treated as any agent's message. Focus, a waiting dialog or a restoring session holds it in the Queue, marked "<title> @ <server>". In a terminal session it is typed only while the agent is at its input box.
- A message to a session that has ended reopens it, as a message from an agent on that server does. A terminal session gets the text once its agent is at its input box. Where the link does not allow reopening, the message is refused and says so.
- A server that does not answer is reported at once. Nothing is kept to send later.

The outcome is `delivered`, `held`, `failed` or `unknown`. `unknown` means the message may have arrived: for a week, repeating the send with the printed `--message-id` never delivers it twice.

A link takes 60 messages an hour, each up to 64,000 characters. Two sessions can trade 20 answers before one is refused; the count starts over after 30 quiet minutes or a message from the human.

## What a link does not protect against

A linked server holds a key that opens only the routes above; the rest of the API refuses it. The reached server stores a hash of the key, and the calling server stores the key itself in its database.

- Agents run as the same operating-system user as their server, so an agent can read that database and the CLI's sign-in file. Link servers whose agents you would trust with what the link allows.
- A message is input to an agent. An agent on a linked server can ask yours to do anything yours is able to do. With reopening on, it can also start the agent of an ended session again.
- Over http, the key and the messages cross the network in the clear. Use https or a private network such as Tailscale.
