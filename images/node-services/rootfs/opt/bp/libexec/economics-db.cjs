#!/usr/bin/node
/*
 * economics-db: the three things the suite itself asks of agent-economics' database (v1.0.8).
 *
 * The component writes a row and gives it a random name of its own, so on its own it cannot
 * tell a record that is sent again from a new one. economics-serve therefore puts the record's
 * name, "bp-usage:<32 hex digits>", into the column override_by, which the component stores
 * unread for these rows, and this program does the rest:
 *   once      (economics-setup, as economics_owner, after the migrations) a unique index over
 *             those names: a second row for one record is refused by the database itself,
 *             whatever failed or was restarted in between;
 *   recorded  (economics-serve, as economics) is the row there? The name is on standard input;
 *   answers   (the service's data/check, as economics) does the database answer a query at all?
 *
 * It uses the component's own copy of the pg module. DATABASE_URL is the one variable read; it
 * is never printed, and of an error only its code is. Exit status: 0 done, answered, or the row
 * is there; 3 it is not; 1 the database did not answer; 2 not called as above.
 */
'use strict';

const { readFileSync } = require('node:fs');
const { Client } = require('/opt/bp/agent-economics/node_modules/pg');

const NAME = /^bp-usage:[0-9a-f]{32}$/;
const ONCE = "CREATE UNIQUE INDEX IF NOT EXISTS bp_usage_record_once "
  + "ON cost_events (override_by) WHERE override_by LIKE 'bp-usage:%'";
// The second condition lets the database use that index.
const RECORDED = "SELECT 1 FROM cost_events WHERE override_by = $1 AND override_by LIKE 'bp-usage:%'";

async function main(mode) {
  const name = mode === 'recorded' ? readFileSync(0, 'utf8') : null;
  if (!['once', 'answers'].includes(mode) && (mode !== 'recorded' || !NAME.test(name))) {
    console.error('economics-db: usage: economics-db once | answers | recorded (the name on standard input)');
    return 2;
  }
  const limit = mode === 'once' ? 60000 : 1500;
  const client = new Client({
    connectionString: process.env.DATABASE_URL,
    connectionTimeoutMillis: mode === 'once' ? 5000 : 1500,
    query_timeout: limit,
    statement_timeout: limit,
  });
  // A connection that breaks between two calls is reported by the next call.
  if (client.on) client.on('error', () => {});
  try {
    await client.connect();
    if (mode !== 'recorded') {
      await client.query({ text: mode === 'once' ? ONCE : 'SELECT 1' });
      return 0;
    }
    return (await client.query({ text: RECORDED, values: [name] })).rows.length > 0 ? 0 : 3;
  } catch (err) {
    console.error(`economics-db: ${mode}: the database did not do it (${(err && err.code) || 'no answer'})`);
    return 1;
  } finally {
    client.end().catch(() => {});
  }
}

main(process.argv[2]).then((code) => process.exit(code));
