"""bpbackup: what /opt/bp/bin/bp runs (plan Task 8.2; decisions of 2026-11-18).

No container can read every volume and none is root, so each owner saves its own data: a
one-shot per row of etc/backup-table, running as that volume's uid, writes its part into the
backups volume, and one more one-shot, as init's uid, makes the archive from the parts.
Restore is the same in reverse. The modules:

  table     the rows of etc/backup-table
  layout    the fixed paths, names and limits; the version; small file helpers
  strictar  the one tar reader used on anything that came out of an archive
  files     the kinds "files" and "sqlite": a volume to a tar and back
  qdrant    the kind "qdrant-snapshot": collections through Qdrant's API
  archive   the manifest, the archive from the parts, and an archive back into parts
  restore   the two phases of a restore and the "every target is fresh" barrier
  doctor    bp doctor
  cli       the command line

The kind "pg-dump" runs on the pinned Postgres image, which has pg_dump and no Python:
its two scripts are in compose.yaml (backup-postgres, restore-stores-postgres) and follow
the same part layout (archive.py, "Parts").
"""
