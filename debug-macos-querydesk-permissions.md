[OPEN] macOS QueryDesk permissions debugging

- Session ID: macos-querydesk-permissions
- Symptom: `duckdb.connect()` fails opening `~/.querydesk/store.duckdb` with `Operation not permitted`.
- Scope: runtime launch environment and local filesystem permissions.
- Rule: no business-logic changes before evidence collection.

## Hypotheses

1. `~/.querydesk` permissions or ownership are incorrect.
2. macOS filesystem flags or extended protections are blocking writes.
3. The current app launch context is sandboxed or lacks privacy permission.
4. The problem is isolated to `~/.querydesk`, not DuckDB itself.

## Evidence Log

- Collected initial `whoami`, `ls -ld ~/.querydesk`, and `ls -lde ~/.querydesk`.
- `whoami` => `lucasribeiro`
- `~/.querydesk` exists and is owned by `lucasribeiro:staff`
- Directory mode is `drwxr-xr-x@`
- No restrictive flags were shown by `ls -lde ~/.querydesk`
- `touch ~/.querydesk/test.txt` succeeded from the current shell
- Python path check confirmed `Path.home() / ".querydesk"` exists and is a directory
- `duckdb.connect('/tmp/querydesk-perm-check.duckdb')` succeeded
- Process inspection shows Trae sandbox wrappers in the command environment, while an unsandboxed Streamlit launch remains healthy

## Interim Conclusion

The current evidence rejects hypotheses 1 and 2 as the primary cause. This is not a broken `~/.querydesk` directory, missing directory, wrong ownership, or immutable-flag problem. The strongest remaining explanation is hypothesis 3: the failing launches happened under a macOS app/IDE launch context that denied the file open path, while the unsandboxed launch works.
