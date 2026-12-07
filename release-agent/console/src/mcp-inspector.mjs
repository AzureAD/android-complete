import fs from 'node:fs/promises';
import fsSync from 'node:fs';
import path from 'node:path';
import { spawn, execFileSync } from 'node:child_process';

let cachedAgencyExe = null;

export function resolveAgencyExecutable() {
  if (cachedAgencyExe) return cachedAgencyExe;
  const candidates = [
    process.env.AGENCY_BIN,
    process.env.APPDATA ? path.join(process.env.APPDATA, 'agency', 'CurrentVersion', 'agency.exe') : null,
  ].filter(Boolean);

  for (const candidate of candidates) {
    if (fsSync.existsSync(candidate)) {
      cachedAgencyExe = candidate;
      return cachedAgencyExe;
    }
  }

  try {
    const cmd = process.platform === 'win32' ? 'where.exe' : 'which';
    const out = execFileSync(cmd, ['agency'], { encoding: 'utf8' }).trim().split(/\r?\n/)[0];
    if (out) {
      cachedAgencyExe = out.trim();
      return cachedAgencyExe;
    }
  } catch {
    // Fall back to PATH lookup
  }

  cachedAgencyExe = 'agency';
  return cachedAgencyExe;
}

/**
 * Parse [mcps.builtins] from agency.toml (handles inline table & section syntax).
 */
export function parseAgencyToml(rawToml) {
  const servers = [];
  const lines = String(rawToml || '').replace(/\r\n/g, '\n').split('\n');
  let currentSection = '';
  let lastComment = '';

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      lastComment = '';
      continue;
    }
    if (line.startsWith('#')) {
      const commentText = line.replace(/^#+\s*/, '').trim();
      if (
        !commentText.toLowerCase().startsWith('docs:') &&
        !commentText.toLowerCase().startsWith('agency configuration')
      ) {
        lastComment = commentText;
      }
      continue;
    }

    const sectionMatch = line.match(/^\[([^\]]+)\]$/);
    if (sectionMatch) {
      currentSection = sectionMatch[1].trim();
      lastComment = '';
      continue;
    }

    if (currentSection === 'mcps.builtins') {
      const inlineMatch = line.match(/^([A-Za-z0-9_-]+)\s*=\s*\{([^}]*)\}/);
      if (inlineMatch) {
        const name = inlineMatch[1];
        const propsRaw = inlineMatch[2];
        const config = {};
        for (const kv of propsRaw.matchAll(/([A-Za-z0-9_-]+)\s*=\s*"([^"]*)"/g)) {
          config[kv[1]] = kv[2];
        }
        servers.push({
          name,
          mcpType: config.type || name,
          source: 'agency.toml',
          config,
          note: lastComment || null,
          canProbeViaAgency: true,
        });
        lastComment = '';
      }
    } else if (currentSection.startsWith('mcps.builtins.')) {
      const name = currentSection.slice('mcps.builtins.'.length);
      let existing = servers.find((s) => s.name === name);
      if (!existing) {
        existing = {
          name,
          mcpType: name,
          source: 'agency.toml',
          config: {},
          note: null,
          canProbeViaAgency: true,
        };
        servers.push(existing);
      }
      const kv = line.match(/^([A-Za-z0-9_-]+)\s*=\s*"([^"]*)"/);
      if (kv) {
        existing.config[kv[1]] = kv[2];
        if (kv[1] === 'type') existing.mcpType = kv[2];
      }
    }
  }

  return servers;
}

function parseJsonc(raw) {
  const stripped = raw
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:\\])\/\/.*$/gm, '$1')
    .replace(/,\s*([}\]])/g, '$1');
  return JSON.parse(stripped);
}

const probeCache = new Map();

export async function listConfiguredMcps(workspaceRoot, liveProxies = {}) {
  const byName = new Map();

  const agencyTomlPath = path.join(workspaceRoot, 'agency.toml');
  if (fsSync.existsSync(agencyTomlPath)) {
    const rawToml = await fs.readFile(agencyTomlPath, 'utf8');
    for (const srv of parseAgencyToml(rawToml)) {
      byName.set(srv.name, srv);
    }
  }

  for (const [proxyName] of Object.entries(liveProxies)) {
    if (!byName.has(proxyName)) {
      byName.set(proxyName, {
        name: proxyName,
        mcpType: proxyName,
        source: 'agency runtime',
        config: { type: proxyName },
        note: 'Auto-injected by Agency runtime',
        canProbeViaAgency: true,
      });
    }
  }

  const vscodeMcpPath = path.join(workspaceRoot, '.vscode', 'mcp.json');
  if (fsSync.existsSync(vscodeMcpPath)) {
    try {
      const parsed = parseJsonc(await fs.readFile(vscodeMcpPath, 'utf8'));
      for (const [name, cfg] of Object.entries(parsed.servers || {})) {
        if (byName.has(name)) {
          byName.get(name).alsoInVscodeMcp = true;
        } else {
          byName.set(name, {
            name,
            mcpType: cfg.type || 'stdio',
            source: '.vscode/mcp.json',
            config: {
              type: cfg.type,
              ...(cfg.url ? { url: cfg.url } : {}),
              ...(cfg.command ? { command: `${cfg.command} ${(cfg.args || []).join(' ')}`.trim() } : {}),
            },
            note: 'Workspace VS Code MCP definition',
            canProbeViaAgency: false,
          });
        }
      }
    } catch {
      // Ignore malformed JSONC
    }
  }

  return [...byName.values()].map((srv) => {
    const proxyUrl = liveProxies[srv.name] || null;
    const cachedProbe = probeCache.get(srv.name) || null;
    return {
      ...srv,
      proxyUrl,
      proxyRunning: Boolean(proxyUrl),
      probe: cachedProbe,
    };
  });
}

export async function probeAgencyMcp(mcpType, serverName = mcpType, workspaceRoot = process.cwd(), timeoutMs = 25000) {
  const exe = resolveAgencyExecutable();
  const startedAt = Date.now();

  return new Promise((resolve) => {
    let settled = false;
    let buffer = '';
    let stderrText = '';
    let initInfo = null;

    const child = spawn(exe, ['mcp', mcpType], {
      cwd: workspaceRoot,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
    });

    const finish = (result) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try {
        child.stdin.end();
      } catch {}
      setTimeout(() => {
        try {
          if (!child.killed) child.kill();
        } catch {}
      }, 250);
      probeCache.set(serverName, result);
      resolve(result);
    };

    const timer = setTimeout(() => {
      finish({
        ok: false,
        checkedAt: new Date().toISOString(),
        latencyMs: Date.now() - startedAt,
        error: `Timed out after ${Math.round(timeoutMs / 1000)}s waiting for ${mcpType} MCP response`,
        stderr: stderrText.slice(-400),
      });
    }, timeoutMs);

    child.on('error', (err) => {
      finish({
        ok: false,
        checkedAt: new Date().toISOString(),
        latencyMs: Date.now() - startedAt,
        error: err.message,
      });
    });

    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (chunk) => {
      stderrText += chunk;
    });

    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      buffer += chunk;
      let newlineIdx;
      while ((newlineIdx = buffer.indexOf('\n')) !== -1) {
        const line = buffer.slice(0, newlineIdx).trim();
        buffer = buffer.slice(newlineIdx + 1);
        if (!line) continue;
        let msg;
        try {
          msg = JSON.parse(line);
        } catch {
          continue;
        }

        if (msg.id === 1) {
          if (msg.error) {
            finish({
              ok: false,
              checkedAt: new Date().toISOString(),
              latencyMs: Date.now() - startedAt,
              error: msg.error.message || JSON.stringify(msg.error),
            });
            return;
          }
          initInfo = msg.result || {};
          child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n');
          child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} }) + '\n');
        } else if (msg.id === 2) {
          if (msg.error) {
            finish({
              ok: false,
              checkedAt: new Date().toISOString(),
              latencyMs: Date.now() - startedAt,
              error: msg.error.message || JSON.stringify(msg.error),
            });
            return;
          }
          const rawTools = msg.result?.tools || [];
          const tools = rawTools.map((t) => ({
            name: t.name,
            description: (t.description || '').split('\n')[0].slice(0, 180),
          }));
          finish({
            ok: true,
            checkedAt: new Date().toISOString(),
            latencyMs: Date.now() - startedAt,
            serverInfo: initInfo?.serverInfo || null,
            instructions: (initInfo?.instructions || '').slice(0, 320),
            toolCount: tools.length,
            tools,
          });
          return;
        }
      }
    });

    child.on('close', (code) => {
      if (!settled) {
        finish({
          ok: false,
          checkedAt: new Date().toISOString(),
          latencyMs: Date.now() - startedAt,
          error: `agency mcp ${mcpType} exited early (code ${code})`,
          stderr: stderrText.slice(-400),
        });
      }
    });

    child.stdin.write(
      JSON.stringify({
        jsonrpc: '2.0',
        id: 1,
        method: 'initialize',
        params: {
          protocolVersion: '2024-11-05',
          capabilities: {},
          clientInfo: { name: 'release-agent-console-pwa', version: '0.2.0' },
        },
      }) + '\n'
    );
  });
}
