#!/usr/bin/env node
/*
 * fetch-play-vitals.js — pull Microsoft Authenticator Google Play Console signals
 * (Android Publisher v3 + Play Developer Reporting v1beta1) and emit array-form JSON
 * compatible with compare-versions.js and the release-monitoring-report workflow:
 *     { "results": { "items": [ [col0,col1,...], [row...], ... ] } }
 *
 * Auth (zero secrets or internal vault names in this script):
 *   1) Azure Key Vault remote RS256 signing (recommended — zero private key on disk):
 *      --config-file <path> | $GOOGLE_PLAY_CONFIG_FILE | ~/.android-release-reports/play-console-config.json
 *      (or env GOOGLE_PLAY_SA_EMAIL + GOOGLE_PLAY_KV_KEY_ID [+ optional GOOGLE_PLAY_KEY_ID])
 *   2) Local GCP Service Account JSON fallback:
 *      --sa-file <path> | $GOOGLE_PLAY_SA_FILE | ~/.android-release-reports/play-console-sa.json
 *
 * Modes:
 *   preflight — verify credentials + both Google Play APIs (exit 0 ok, 2 missing, 4 403, 5 error)
 *   tracks    — release lifecycle & review state on alpha / beta / production
 *   vitals    — version-over-version ANR, crash, and startup rates (array-form JSON)
 *   anrs      — top ANR (or CRASH) errorIssues clusters with true firstAppVersion (array-form JSON)
 */

const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const { execFileSync } = require('child_process');

const PUBLISHER_BASE = 'https://androidpublisher.googleapis.com/androidpublisher/v3';
const REPORTING_BASE = 'https://playdeveloperreporting.googleapis.com/v1beta1';
const DEFAULT_TOKEN_URI = 'https://oauth2.googleapis.com/token';
const DEFAULT_SCOPES = [
  'https://www.googleapis.com/auth/playdeveloperreporting',
  'https://www.googleapis.com/auth/androidpublisher',
].join(' ');
const KV_RESOURCE = 'https://vault.azure.net';
const DEFAULT_PACKAGE = 'com.azure.authenticator';

function parseArgs(argv) {
  const a = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const t = argv[i];
    if (t.startsWith('--')) {
      const k = t.slice(2);
      const v = argv[i + 1] && !argv[i + 1].startsWith('--') ? argv[++i] : true;
      a[k] = v;
    } else {
      a._.push(t);
    }
  }
  return a;
}

const b64u = (buf) => Buffer.from(buf).toString('base64url');

function resolveCreds(args) {
  // 1) Env Key Vault mode
  if (process.env.GOOGLE_PLAY_SA_EMAIL && process.env.GOOGLE_PLAY_KV_KEY_ID) {
    return {
      status: 'ok',
      mode: 'key_vault',
      client_email: process.env.GOOGLE_PLAY_SA_EMAIL.trim(),
      key_vault_kid: process.env.GOOGLE_PLAY_KV_KEY_ID.trim().replace(/\/+$/, ''),
      private_key_id: (process.env.GOOGLE_PLAY_KEY_ID || '').trim() || null,
      token_uri: DEFAULT_TOKEN_URI,
      source: 'env',
    };
  }
  // 2) Local non-secret Key Vault config file
  const kvPath =
    args['config-file'] ||
    process.env.GOOGLE_PLAY_CONFIG_FILE ||
    path.join(os.homedir(), '.android-release-reports', 'play-console-config.json');
  if (!args['sa-file'] && fs.existsSync(kvPath)) {
    const raw = JSON.parse(fs.readFileSync(kvPath, 'utf8'));
    if (!raw.client_email || !raw.key_vault_kid) {
      return { status: 'error', detail: `Invalid Key Vault config at ${kvPath}` };
    }
    return {
      status: 'ok',
      mode: 'key_vault',
      client_email: String(raw.client_email).trim(),
      key_vault_kid: String(raw.key_vault_kid).trim().replace(/\/+$/, ''),
      private_key_id: raw.private_key_id ? String(raw.private_key_id).trim() : null,
      token_uri: String(raw.token_uri || DEFAULT_TOKEN_URI).trim(),
      source: kvPath,
    };
  }
  // 3) Local SA JSON fallback
  const saPath =
    args['sa-file'] ||
    process.env.GOOGLE_PLAY_SA_FILE ||
    path.join(os.homedir(), '.android-release-reports', 'play-console-sa.json');
  if (fs.existsSync(saPath)) {
    const raw = JSON.parse(fs.readFileSync(saPath, 'utf8'));
    if (!raw.client_email || !raw.private_key) {
      return { status: 'error', detail: `Invalid SA JSON at ${saPath}` };
    }
    return {
      status: 'ok',
      mode: 'local_sa',
      client_email: String(raw.client_email).trim(),
      private_key: String(raw.private_key),
      private_key_id: raw.private_key_id ? String(raw.private_key_id).trim() : null,
      token_uri: String(raw.token_uri || DEFAULT_TOKEN_URI).trim(),
      source: saPath,
    };
  }
  return {
    status: 'missing',
    detail: `No Play Console config at ${kvPath} or SA JSON at ${saPath}`,
  };
}

function getAzKvToken() {
  const isWin = process.platform === 'win32';
  const cmd = isWin ? 'az.cmd' : 'az';
  const out = execFileSync(
    cmd,
    ['account', 'get-access-token', '--resource', KV_RESOURCE, '--query', 'accessToken', '-o', 'tsv'],
    { encoding: 'utf8', timeout: 25000, shell: isWin }
  );
  const tok = out.trim();
  if (!tok) throw new Error('Could not acquire Azure Key Vault token via az login');
  return tok;
}

async function signJwt(cred, signingInput) {
  if (cred.mode === 'key_vault') {
    const kvTok = getAzKvToken();
    const digest = crypto.createHash('sha256').update(signingInput).digest('base64url');
    const resp = await fetch(`${cred.key_vault_kid}/sign?api-version=7.4`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${kvTok}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ alg: 'RS256', value: digest }),
    });
    const body = await resp.json();
    if (!resp.ok || !body.value) {
      throw new Error(`Key Vault sign failed (HTTP ${resp.status}): ${JSON.stringify(body).slice(0, 200)}`);
    }
    return body.value;
  }
  return crypto.createSign('RSA-SHA256').update(signingInput).sign(cred.private_key, 'base64url');
}

async function mintAccessToken(cred) {
  const now = Math.floor(Date.now() / 1000);
  const header = { alg: 'RS256', typ: 'JWT' };
  if (cred.private_key_id) header.kid = cred.private_key_id;
  const claims = {
    iss: cred.client_email,
    scope: DEFAULT_SCOPES,
    aud: cred.token_uri,
    iat: now,
    exp: now + 3600,
  };
  const signingInput = `${b64u(JSON.stringify(header))}.${b64u(JSON.stringify(claims))}`;
  const sig = await signJwt(cred, signingInput);
  const resp = await fetch(cred.token_uri, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      grant_type: 'urn:ietf:params:oauth:grant-type:jwt-bearer',
      assertion: `${signingInput}.${sig}`,
    }),
  });
  const body = await resp.json();
  if (!resp.ok || !body.access_token) {
    throw new Error(`Google OAuth token exchange failed (HTTP ${resp.status}): ${JSON.stringify(body).slice(0, 200)}`);
  }
  return body.access_token;
}

const decPct = (v) => {
  const raw = v && typeof v === 'object' ? v.value : v;
  if (raw == null || raw === '') return null;
  const n = parseFloat(String(raw));
  return Number.isFinite(n) ? +(n * 100).toFixed(3) : null;
};

const decNum = (v) => {
  const raw = v && typeof v === 'object' ? v.value : v;
  if (raw == null || raw === '') return null;
  const n = parseFloat(String(raw));
  return Number.isFinite(n) ? Math.round(n) : null;
};

function writeOut(obj, outPath) {
  const text = JSON.stringify(obj, null, 2) + '\n';
  if (outPath) {
    fs.mkdirSync(path.dirname(path.resolve(outPath)), { recursive: true });
    fs.writeFileSync(outPath, text, 'utf8');
  }
  process.stdout.write(text);
}

async function resolveVersionCodes(pkg, token, versionName) {
  const resp = await fetch(`${REPORTING_BASE}/apps/${encodeURIComponent(pkg)}:fetchReleaseFilterOptions`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!resp.ok) return [];
  const data = await resp.json();
  const codes = new Set();
  for (const trk of data.tracks || []) {
    for (const rel of trk.servingReleases || []) {
      if (rel.displayName && String(rel.displayName).includes(String(versionName))) {
        for (const vc of rel.versionCodes || []) codes.add(String(vc));
      }
    }
  }
  return [...codes];
}

async function queryMetricSet(pkg, token, metricSet, metrics, timeline, versionCodes) {
  const payload = { timelineSpec: timeline, metrics };
  if (versionCodes && versionCodes.length > 0) {
    payload.filter = versionCodes.slice(0, 8).map((vc) => `versionCode = ${vc}`).join(' OR ');
  }
  const resp = await fetch(`${REPORTING_BASE}/apps/${encodeURIComponent(pkg)}/${metricSet}:query`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!resp.ok) return null;
  const body = await resp.json();
  const rows = body.rows || [];
  if (!rows.length) return {};
  const last = rows[rows.length - 1];
  const map = {};
  for (const m of last.metrics || []) map[m.metric] = m.decimalValue;
  return map;
}

async function cmdPreflight(args, pkg) {
  const cred = resolveCreds(args);
  if (cred.status !== 'ok') {
    writeOut({ status: cred.status, detail: cred.detail }, args.out);
    process.exit(cred.status === 'missing' ? 2 : 5);
  }
  try {
    const token = await mintAccessToken(cred);
    const auth = { Authorization: `Bearer ${token}` };
    const r1 = await fetch(`${PUBLISHER_BASE}/applications/${encodeURIComponent(pkg)}/tracks/production/releases`, { headers: auth });
    const r2 = await fetch(`${REPORTING_BASE}/apps/${encodeURIComponent(pkg)}/anrRateMetricSet`, { headers: auth });
    if (r1.status === 403 || r2.status === 403) {
      writeOut({ status: 'permission_pending', publisherStatus: r1.status, reportingStatus: r2.status, mode: cred.mode }, args.out);
      process.exit(4);
    }
    if (!r1.ok || !r2.ok) {
      writeOut({ status: 'error', publisherStatus: r1.status, reportingStatus: r2.status, mode: cred.mode }, args.out);
      process.exit(5);
    }
    writeOut({ status: 'ok', mode: cred.mode, publisherStatus: r1.status, reportingStatus: r2.status }, args.out);
  } catch (e) {
    writeOut({ status: 'error', detail: e.message }, args.out);
    process.exit(5);
  }
}

async function cmdTracks(args, pkg, token) {
  const tracks = String(args.tracks || 'alpha,beta,production').split(',').map((s) => s.trim()).filter(Boolean);
  const cols = ['track', 'releaseName', 'lifecycleState', 'versionCodes'];
  const items = [cols];
  for (const trk of tracks) {
    const r = await fetch(
      `${PUBLISHER_BASE}/applications/${encodeURIComponent(pkg)}/tracks/${encodeURIComponent(trk)}/releases`,
      { headers: { Authorization: `Bearer ${token}` } }
    );
    if (!r.ok) {
      items.push([trk, '', `HTTP_${r.status}`, '']);
      continue;
    }
    const body = await r.json();
    const rels = body.releases || [];
    if (!rels.length) {
      items.push([trk, '', 'NONE', '']);
      continue;
    }
    for (const rel of rels.slice(0, 3)) {
      const codes = (rel.activeArtifacts || []).map((x) => x.versionCode).filter(Boolean).join(',');
      items.push([trk, rel.releaseName || '', rel.releaseLifecycleState || '', codes]);
    }
  }
  writeOut({ results: { items } }, args.out);
}

async function resolveDailyFreshnessEnd(pkg, token) {
  try {
    const resp = await fetch(`${REPORTING_BASE}/apps/${encodeURIComponent(pkg)}/anrRateMetricSet`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (resp.ok) {
      const info = await resp.json();
      const daily = ((info.freshnessInfo || {}).freshnesses || []).find(
        (f) => f && f.aggregationPeriod === 'DAILY' && f.latestEndTime
      );
      if (daily && daily.latestEndTime.year && daily.latestEndTime.month && daily.latestEndTime.day) {
        return new Date(Date.UTC(daily.latestEndTime.year, daily.latestEndTime.month - 1, daily.latestEndTime.day));
      }
    }
  } catch (_) {
    // Fall back to America/Los_Angeles calendar date (minus 8h from UTC).
  }
  return new Date(Date.now() - 8 * 3600 * 1000);
}

async function cmdVitals(args, pkg, token) {
  const days = parseInt(args.days || '14', 10);
  const end = await resolveDailyFreshnessEnd(pkg, token);
  const start = new Date(end.getTime() - Math.max(1, days) * 86400 * 1000);
  const timeline = {
    aggregationPeriod: 'DAILY',
    startTime: { year: start.getUTCFullYear(), month: start.getUTCMonth() + 1, day: start.getUTCDate() },
    endTime: { year: end.getUTCFullYear(), month: end.getUTCMonth() + 1, day: end.getUTCDate() },
  };
  const versions = [];
  if (args.version) versions.push({ label: String(args.version), explicitCodes: args['codes-new'] });
  if (args.base) versions.push({ label: String(args.base), explicitCodes: args['codes-base'] });
  if (!versions.length) versions.push({ label: 'all', explicitCodes: null });

  const cols = [
    'AppVersion', 'versionCodes', 'distinctUsers',
    'anrRatePct', 'userPerceivedAnrRatePct',
    'crashRatePct', 'userPerceivedCrashRatePct',
    'slowColdStartPct', 'slowWarmStartPct',
  ];
  const items = [cols];

  for (const v of versions) {
    let codes = [];
    if (v.explicitCodes) {
      codes = String(v.explicitCodes).split(',').map((s) => s.trim()).filter(Boolean);
    } else if (v.label !== 'all') {
      codes = await resolveVersionCodes(pkg, token, v.label);
    }
    const [anr, crash, startM] = await Promise.all([
      queryMetricSet(pkg, token, 'anrRateMetricSet', ['anrRate', 'userPerceivedAnrRate', 'distinctUsers'], timeline, codes),
      queryMetricSet(pkg, token, 'crashRateMetricSet', ['crashRate', 'userPerceivedCrashRate'], timeline, codes),
      queryMetricSet(pkg, token, 'slowStartRateMetricSet', ['slowStartRate'], timeline, codes),
    ]);
    items.push([
      v.label,
      codes.join(','),
      decNum(anr && anr.distinctUsers),
      decPct(anr && anr.anrRate),
      decPct(anr && anr.userPerceivedAnrRate),
      decPct(crash && crash.crashRate),
      decPct(crash && crash.userPerceivedCrashRate),
      decPct(startM && startM.slowStartRate),
      null,
    ]);
  }
  writeOut({ results: { items } }, args.out);
}

async function cmdAnrs(args, pkg, token) {
  const issueType = String(args.type || 'ANR').toUpperCase();
  const top = parseInt(args.top || '15', 10);
  const filters = [`errorIssueType = ${issueType}`];
  let codes = [];
  if (args.codes) {
    codes = String(args.codes).split(',').map((s) => s.trim()).filter(Boolean);
  } else if (args.version) {
    codes = await resolveVersionCodes(pkg, token, args.version);
  }
  if (codes.length) {
    filters.push('(' + codes.slice(0, 8).map((c) => `versionCode = ${c}`).join(' OR ') + ')');
  }
  const qs = new URLSearchParams({
    filter: filters.join(' AND '),
    orderBy: 'distinctUsers desc',
    pageSize: String(Math.min(100, Math.max(1, top))),
  });
  const resp = await fetch(
    `${REPORTING_BASE}/apps/${encodeURIComponent(pkg)}/errorIssues:search?${qs.toString()}`,
    { headers: { Authorization: `Bearer ${token}` } }
  );
  if (!resp.ok) {
    throw new Error(`errorIssues:search failed (HTTP ${resp.status}): ${(await resp.text()).slice(0, 200)}`);
  }
  const body = await resp.json();
  const cols = [
    'type', 'cause', 'location', 'distinctUsers', 'errorReportCount',
    'firstMatchingVersionCode', 'lastMatchingVersionCode', 'issueUri',
  ];
  const items = [cols];
  for (const iss of body.errorIssues || []) {
    const firstVc = iss.firstAppVersion && iss.firstAppVersion.versionCode ? String(iss.firstAppVersion.versionCode) : '';
    const lastVc = iss.lastAppVersion && iss.lastAppVersion.versionCode ? String(iss.lastAppVersion.versionCode) : '';
    items.push([
      iss.type || issueType,
      iss.cause || '',
      iss.location || '',
      parseInt(iss.distinctUsers || '0', 10),
      parseInt(iss.errorReportCount || '0', 10),
      firstVc,
      lastVc,
      iss.issueUri || '',
    ]);
  }
  writeOut({ results: { items } }, args.out);
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const mode = args._[0];
  const pkg = String(args.package || DEFAULT_PACKAGE);
  if (!mode || !['preflight', 'tracks', 'vitals', 'anrs'].includes(mode)) {
    console.error('usage: fetch-play-vitals.js <preflight|tracks|vitals|anrs> [--version V] [--base B] [--days 14] [--out FILE]');
    process.exit(2);
  }
  if (mode === 'preflight') {
    await cmdPreflight(args, pkg);
    return;
  }
  const cred = resolveCreds(args);
  if (cred.status !== 'ok') {
    console.error(cred.detail);
    process.exit(cred.status === 'missing' ? 2 : 5);
  }
  const token = await mintAccessToken(cred);
  if (mode === 'tracks') await cmdTracks(args, pkg, token);
  else if (mode === 'vitals') await cmdVitals(args, pkg, token);
  else if (mode === 'anrs') await cmdAnrs(args, pkg, token);
}

main().catch((e) => {
  console.error(e.message);
  process.exit(1);
});
