// The Chrome native messaging helper as a test Chrome gets it: a copy of the real helper and client in the profile,
// registered in the profile's own NativeMessagingHosts (Chromium looks there for a --user-data-dir), run by a wrapper
// that gives it a HOME inside the profile: what it writes under ~ (its crash log, ~/Library/Logs/<app>/chrome-helper.log)
// lands in the test's folder, never in the owner's (the test Chrome itself, and so the helper, has the real HOME).
import { chmodSync, copyFileSync, mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const q = s => `'${String(s).replaceAll("'", `'\\''`)}'`;  // a single-quoted shell word

export function copyHelper(profile, root) {  // before the launch: the files, as install.sh copies them out of ~/Documents
  const dir = join(profile, 'helper'), home = join(profile, 'home');
  mkdirSync(dir, { recursive: true });
  mkdirSync(home, { recursive: true });
  copyFileSync(join(root, 'packaging', 'chrome', 'waudio_native.py'), join(dir, 'waudio_native.py'));
  copyFileSync(join(root, 'clients', 'python', 'waudio_client.py'), join(dir, 'waudio_client.py'));
  const run = join(dir, 'run.sh');
  writeFileSync(run, `#!/bin/sh\nHOME=${q(home)} exec ${q(join(dir, 'waudio_native.py'))} "$@"\n`);
  chmodSync(run, 0o755);
  return run;
}

export function registerHelper(profile, hostName, extId) {  // once the extension's id is known: -> the registration's file
  const hosts = join(profile, 'NativeMessagingHosts');
  mkdirSync(hosts, { recursive: true });
  const file = join(hosts, `${hostName}.json`);
  writeFileSync(file, JSON.stringify({ name: hostName, description: 'test', path: join(profile, 'helper', 'run.sh'),
    type: 'stdio', allowed_origins: [`chrome-extension://${extId}/`] }));
  return file;
}
