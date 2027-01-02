# Linked Servers

The human links two Waypoint servers in the app. An agent then reaches a session
of the other one as `<id>@<server>`, through its own server. A bare id always
means this server.

```bash
waypoint servers list                           # the links: which way, and what each allows (read, reopen)
waypoint sessions list --server <server>
waypoint sessions show <id>@<server>
waypoint sessions output <id>@<server> --messages 20 --compact   # or `events`; needs reading allowed
waypoint sessions send <id>@<server> "<text>"
```

A link allows these and nothing else. Every other command refuses an address,
`wait` and `--follow` included, so poll `show` for a status.

A send to an ended session reopens it where the link allows `reopen`. Where it
does not, the send is refused and says so: tell the human, who can allow it in
Settings → Linked servers of that session's server.

## Send outcomes

- `delivered`, or `held` (queued there: Focus, a dialog, a restore): exit 0.
- `failed`, or a refusal: exit 1, it did not arrive. A server that does not
  answer is reported at once, and nothing is kept to send later.
- `unknown`: exit 3, it may have arrived. Repeat it only with the printed
  `--message-id`, since a new send could deliver it twice.

## Headers and answers

The receiving server writes the `[wp-msg from=<id>@<server>]` header, so send the
text alone. The header carries `reply-to` where the message asks for an answer
(by default a first message does and an answer does not; `--reply` or
`--no-reply` decides) and that server has a way back. `"can_reply": false` in
your result means it has none, so read the answer with `output`.
