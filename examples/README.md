# Examples

`counter/` is a small application with a database that the tests of OpsTend install, update, stop and restore.
It shows its version and the last value that was saved.

```sh
podman build --build-arg VERSION=2 -t localhost/counter counter
podman run --rm -p 127.0.0.1:8080:8080 -v counter:/data localhost/counter
```

| Variable | Effect |
| --- | --- |
| `START_DELAY_S` | the start takes this many seconds |
| `FAIL_START=1` | the start fails |
| `IGNORE_STOP=1` | a request to stop is ignored, so it must be killed |
| `MEMORY_MIB` | takes this much memory |

`counter/prove.sh` tries all of this in a throwaway machine, cuts its power and compares the data:
`opstend-lab run <local file> prove.sh app.py Containerfile`.
