import path from 'node:path';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

export const PORT = Number(process.env.PORT || 4317);
export const HOST = process.env.HOST || '127.0.0.1';

export const WORKSPACE_ROOT = path.resolve(__dirname, '..', '..', '..');
export const RELEASE_AGENT_ROOT = path.resolve(__dirname, '..', '..');

let activeWorkspace = path.resolve(process.env.AGENCY_WORKSPACE || WORKSPACE_ROOT);

export function getWorkspaceRoot() {
  return activeWorkspace;
}

export function setWorkspaceRoot(nextPath) {
  const resolved = path.resolve(nextPath);
  if (!fs.existsSync(resolved) || !fs.statSync(resolved).isDirectory()) {
    throw new Error(`Directory does not exist: ${resolved}`);
  }
  activeWorkspace = resolved;
  return activeWorkspace;
}

export function getReleaseAgentRoot() {
  if (process.env.RELEASE_AGENT_ROOT) {
    return path.resolve(process.env.RELEASE_AGENT_ROOT);
  }
  const candidate = path.join(activeWorkspace, 'release-agent');
  if (fs.existsSync(candidate) && fs.statSync(candidate).isDirectory()) {
    return candidate;
  }
  return RELEASE_AGENT_ROOT;
}

export const RUNS_ROOT = path.join(getWorkspaceRoot(), '.release-runs');

export function getRunsRoot() {
  if (process.env.RELEASE_RUNS_ROOT) {
    return path.resolve(process.env.RELEASE_RUNS_ROOT);
  }
  return path.join(getWorkspaceRoot(), '.release-runs');
}
