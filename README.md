# MTE Monitor runner

This repository hosts the public execution wrapper for MTE. Market data, research code and observation results are managed in private repositories.

## Initial acceptance

Open **Actions → MTE initial acceptance → Run workflow**, select `main` and leave **real** unchecked to run the synthetic tests. The workflow uses a standard GitHub-hosted Ubuntu runner and launches only through manual dispatch.

Private observation additionally requires a protected `main`, a dedicated `mte-initial-acceptance` Environment restricted to `main`, and its explicit enable flag. Review the exact workflow revision and verify server-side protection for private research refs before installing any write credential or enabling the private job.

## Operation and recovery

Separate credentials are used for source reads, pinned research reads and observation publication. An unchanged source revision produces no duplicate observation. Private output goes to a dedicated storage ref. Public logs emit fixed status messages. The workflow uses no cache, uploaded artifact or job summary for observation output.

For a failed or cancelled private run, disable activation if credential exposure or input integrity is in question. Inspect private evidence, reconcile whether the source revision was already saved, then rerun from the reviewed revision. Do not overwrite an existing observation. Keep the activation flag disabled during setup and recovery.

No scheduled execution is configured. The observation workflow is an acceptance tool and produces no trading recommendations.
