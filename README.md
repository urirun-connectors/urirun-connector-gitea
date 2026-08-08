# urirun-connector-gitea

One URI Process adapter for both Gitea and Forgejo installations. It exposes
normalized forge snapshots and exact-head branch/PR operations with independent
read-back receipts.

```sh
export GITEA_API_URL=https://git.example.com/api/v1
export GITEA_TOKEN_REF=getv://GITEA_TOKEN
export URIRUN_SECRET_ALLOW=getv://GITEA_TOKEN
```

Licensed under Apache-2.0.
