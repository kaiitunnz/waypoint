# Restart Safety

Before backend or full-stack restart:

1. Run `waypoint sessions list`.
2. Surface sessions that are `running` or `waiting_input`.
3. Confirm the checked-out branch is current so the restart deploys the code you
   expect (`restart` deploys the on-disk checkout, not `main` — see
   `lifecycle.md`).
4. Ask the user to confirm interruption — **every time**. Permission for one
   restart does not carry over to a later one in the same session; each restart
   is separately disruptive, so re-ask (a yes/no question) before each.
5. Prefer daemon-backed restart so the caller is not killed mid-command.

Commands:

```bash
waypointctl daemon start
waypointctl restart backend
waypointctl restart all
```

Avoid `--wait` from inside a hosted backend process unless the user understands
the caller may be interrupted. Sessions keep running while the restart prepares
and are interrupted at the switch. After it returns, verify with the polling loop
in `lifecycle.md` (do **not** use `waypointctl logs` here — it blocks like
`tail -f`; see `observe.md`).
