# n8n

n8n is a flexible AI workflow automation for technical teams.
It allows you to build flexible workflows focused on deep data integration.

## Install

Instantiate the module with:

    add-module ghcr.io/nethserver/n8n:latest 1

The output of the command will return the instance name.
Output example:

    {"module_id": "n8n", "image_name": "n8n", "image_url": "ghcr.io/nethserver/n8n:latest"}

## Configure

Let's assume that the n8n instance is named `n8n1`.

Launch `configure-module`, by setting the following parameters:


- `lets_encrypt`: Set Letsecnrypt to True or False, Default is False
- `http2https`: set redirect to True or False, Default is True
- `host`: the traefik host url for the project
- `timezone`: Set timezone, default is UTC

Example:

    api-cli run module/n8n1/configure-module --data '{"host": "n8n.domain.com"}'

    or if modifying another value: 

    api-cli run module/n8n5/configure-module --data '{"host": "n8n.domain.com","n8n_name": "Myn8n"}'

    api-cli run module/n8n1/configure-module --data '{
        "host": "n8n.host.org",
        "lets_encrypt": false,
        "http2https": true,
    }'


The above command will:
- start and configure the n8n instance
- Optionally enable https redirect
- Configure letsencrypt certificate
- Set the timezone for the app

After configuration n8n can be accessed under the set host/FQDN to configure an admin user.

## Upgrading from PostgreSQL 16

The first NS8 update from a PostgreSQL 16 release automatically copies
the database to PostgreSQL 18. The editor, webhooks and scheduled workflows
are unavailable during the copy. Drain running executions and arrange for
webhook senders to retry. Allow time for the dump, restore and verification.

Before updating, take an NS8 backup and record the current **numbered**
module image. If upgrading from n8n 2, review the [n8n 3 breaking
changes](https://docs.n8n.io/changelog/v30-breaking-changes/) as well.
Allow twice the size of the old database volume plus 1 GiB free on the
destination disk for the temporary dump, database copy, indexes and
transaction log. Leave extra space for image downloads. Fresh installs,
restores and clones can assign `pgsql-data-v18` to an additional disk.
During an update, the migration uses an existing empty destination volume.
Otherwise it creates the destination alongside `pgsql-data` on an
NS8-managed additional disk, or uses the default Podman disk.

The module checks the schema and table counts before allowing n8n to use
`pgsql-data-v18`. An instance that was stopped stays stopped. After the
update, verify the owner login, workflows, credentials and execution history,
then run an NS8 backup. The original `pgsql-data` volume is removed
automatically once NS8 confirms a successful backup of the new database.
If backups are disabled or fail, both volumes remain on disk.

### Recovering a failed update

Inspect the update log and migration phase on the module's node. Replace
`n8n1` with the affected instance.

    runagent -m n8n1 cat postgres-migration.json
    runagent -m n8n1 systemctl --user status n8n.service n8n-pgsql.service n8n-server.service n8n-runners.service

Correct the reported problem. Retry from the cluster leader with the same
target image, substituting its tag for `<version>`.

    update-module --force ghcr.io/nethserver/n8n:<version> n8n1

* **converting** — PostgreSQL 16 still holds the authoritative data. If a
  preflight check failed while n8n was running, backups can still capture
  that database. Retry or roll back before restarting the app or rebooting
  the node. Moving the database volume in place with `volumectl move-volume`
  preserves its migration identity. Retry the update after moving it.
  Complete migration or roll back before cloning or moving the whole
  instance to another node. Retry rebuilds only the incomplete target
  created by this migration. To roll
  back instead, confirm the update has ended and no migration helper
  (`n8n-source` or `n8n-restore`) is running. Reinstall the exact previous
  image from the leader, then restart the previously running service on
  its node. For an instance previously on 0.0.6, use the commands below.
    ```sh
    update-module ghcr.io/nethserver/n8n:0.0.6 n8n1
    runagent -m n8n1 systemctl --user restart n8n.service
    ```

* **starting** or **ready** — PostgreSQL 18 may have accepted writes.
  Cutover waits up to 15 minutes for n8n readiness. If the time expires,
  a retry waits for an active n8n server to finish its schema migrations.
  Retry keeps PostgreSQL 18. Never reconnect the old volume. For disaster
  recovery, restore a verified backup and account for any later writes.

If the phase is missing or unknown, inspect the volumes and logs before
taking any recovery action. Never remove a volume to force a retry.

## Smarthost setting discovery

Some configuration settings, like the smarthost setup, are not part of the
`configure-module` action input: they are discovered by looking at some
Redis keys.  To ensure the module is always up-to-date with the
centralized [smarthost
setup](https://nethserver.github.io/ns8-core/core/smarthost/) every time
kickstart starts, the command `bin/discover-smarthost` runs and refreshes
the `state/smarthost.env` file with fresh values from Redis.

Furthermore if smarthost setup is changed when ns8-n8n is already
running, the event handler `events/smarthost-changed/10reload_services`
restarts the main module service.

See also the `systemd/user/n8n-server.service` file.

This setting discovery is just an example to understand how the module is
expected to work: it can be rewritten or discarded completely.

## Uninstall

To uninstall the instance:

    remove-module --no-preserve n8n1

## Testing

The [ns8-n8n-tests skill](skills/ns8-n8n-tests/SKILL.md) exercises the cluster administration interface, the n8n editor, task runners and authenticated webhooks. Use its seed and verify commands on the same instance to test an upgrade. Keep the private fixture state outside CI artifacts.

The Test module workflow runs the Robot suite on disposable NS8 nodes. It tests a clean install and an upgrade from the numbered baseline release. The suite removes the instance it creates on each disposable node.

## UI translation

Translated with [Weblate](https://hosted.weblate.org/projects/ns8/).

To setup the translation process:

- add [GitHub Weblate app](https://docs.weblate.org/en/latest/admin/continuous.html#github-setup) to your repository
- add your repository to [hosted.weblate.org]((https://hosted.weblate.org) or ask a NethServer developer to add it to ns8 Weblate project
