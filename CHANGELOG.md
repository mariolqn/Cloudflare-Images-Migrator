# Changelog

## 2.0.0 — 2026-12-24

Cloudflare Images Migrator now previews a migration offline before uploading anything. Version 2 also adds signed delivery for private photos, concurrent uploads and recovery for interrupted migrations.

### Upgrading from 1.x

- Use **Python 3.11 or later**. Both `cf-images-migrate` and `cloudflare-images-migrator` are still available.
- **Add `--apply` to scripts that should upload or edit files.** The default command now previews the migration without credentials.
- Set `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` in the environment. Remove tokens from command lines and YAML. The CLI no longer reads `.env` automatically.
- Review the [new configuration example](https://github.com/mariolqn/Cloudflare-Images-Migrator/blob/v2.0.0/config.yaml.example). Remote imports require an explicit `--allow-host` for each HTTPS host. Simple local SVGs require `--allow-svg`.
- The new cache separates accounts and access settings. It ignores the 1.x tracking database, so the first run can upload previously tracked images again. Legacy security tiers and compliance reports have been removed.

### Private photos

- Use `--private-prefix /media` to write stable application routes or `--private --manifest-only --manifest PATH` to leave references untouched.
- Private uploads use Cloudflare-generated IDs. The CLI checks all variants for public access overrides and verifies the access setting on returned images.
- The [server-side signing helper](https://github.com/mariolqn/Cloudflare-Images-Migrator/tree/v2.0.0#private-photos) issues short-lived links after your application authorizes the viewer. Keep originals out of public deployments. Existing public images remain public.

### Performance and reliability

- Reuse one HTTP connection pool with bounded concurrency, a shared rate limit and retries for safe failures. The CLI avoids replaying ambiguous uploads.
- Group identical local files by the SHA-256 digest of the upload bytes. Validate cached IDs directly instead of listing the full Cloudflare library.
- Use Cloudflare's returned account hash and chosen variant. Resolve relative paths per document and update exact references, preserving surrounding markup and line endings.
- Validate local images and ZIP entries before uploading. Strip detected metadata from supported static photos while preserving orientation.
- Stage source edits, detect concurrent changes and roll back failed replacements. Export a JSON manifest or CSV report for each run.

### Try it

Preview first, then write the migrated project to a fresh directory after configuring your Cloudflare credentials.

```sh
cf-images-migrate ./site --verbose
cf-images-migrate ./site --apply --output-dir ./site-migrated
```

The release includes a Python wheel, a source archive and SHA-256 checksums. To install the downloaded wheel, run `python -m pip install ./cloudflare_images_migrator-2.0.0-py3-none-any.whl`.
