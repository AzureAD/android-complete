import fs from 'node:fs/promises';
import fsSync from 'node:fs';
import path from 'node:path';

/**
 * Minimal YAML frontmatter parser for SKILL.md and .agent.md files.
 */
export function parseFrontmatter(markdown) {
  const normalized = String(markdown || '').replace(/\r\n/g, '\n');
  if (!normalized.startsWith('---\n')) {
    return { attributes: {}, body: markdown };
  }
  const endIdx = normalized.indexOf('\n---\n', 4);
  if (endIdx === -1) {
    return { attributes: {}, body: markdown };
  }
  const rawYaml = normalized.slice(4, endIdx);
  const body = normalized.slice(endIdx + 5).trim();
  const attributes = {};

  let currentKey = null;
  for (const line of rawYaml.split('\n')) {
    const match = line.match(/^([A-Za-z0-9_-]+)\s*:\s*(.*)$/);
    if (match) {
      currentKey = match[1];
      let val = match[2].trim();
      if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
        val = val.slice(1, -1);
      }
      if (val === 'true') attributes[currentKey] = true;
      else if (val === 'false') attributes[currentKey] = false;
      else attributes[currentKey] = val;
    } else if (currentKey && /^\s+\S/.test(line) && typeof attributes[currentKey] === 'string') {
      attributes[currentKey] = `${attributes[currentKey]} ${line.trim()}`.trim();
    }
  }

  return { attributes, body };
}

/**
 * Extract quoted trigger phrases from a skill description for quick-try chips.
 */
export function extractTriggers(description = '') {
  const matches = [...String(description).matchAll(/["']([^"']{3,60})["']/g)]
    .map((m) => m[1].trim())
    .filter((t) => !t.includes('<') && !t.includes('/') && !t.startsWith('.'));
  return [...new Set(matches)].slice(0, 4);
}

export async function discoverWorkspaceCatalog(workspaceRoot) {
  const skills = [];
  const agents = [];

  // 1. Discover .github/skills/*/SKILL.md
  const skillsDir = path.join(workspaceRoot, '.github', 'skills');
  if (fsSync.existsSync(skillsDir)) {
    const entries = await fs.readdir(skillsDir, { withFileTypes: true });
    for (const entry of entries) {
      if (!entry.isDirectory()) continue;
      const skillFile = path.join(skillsDir, entry.name, 'SKILL.md');
      if (!fsSync.existsSync(skillFile)) continue;
      try {
        const raw = await fs.readFile(skillFile, 'utf8');
        const { attributes, body } = parseFrontmatter(raw);
        const name = attributes.name || entry.name;
        const description = attributes.description || '';
        skills.push({
          name,
          folder: entry.name,
          source: '.github/skills',
          path: skillFile,
          description,
          triggers: extractTriggers(description),
          preview: body.slice(0, 600),
        });
      } catch {
        // Ignore unreadable skill files
      }
    }
  }

  // 2. Optionally discover release-agent/skill/SKILL.md when present (safe no-op if absent)
  const releaseAgentSkill = path.join(workspaceRoot, 'release-agent', 'skill', 'SKILL.md');
  try {
    if (fsSync.existsSync(releaseAgentSkill) && fsSync.statSync(releaseAgentSkill).isFile()) {
      const raw = await fs.readFile(releaseAgentSkill, 'utf8');
      const { attributes, body } = parseFrontmatter(raw);
      const name = attributes.name || 'release-agent';
      if (!skills.some((s) => s.name === name)) {
        const description = attributes.description || 'Android release orchestrator skill.';
        skills.push({
          name,
          folder: 'release-agent/skill',
          source: 'release-agent',
          path: releaseAgentSkill,
          description,
          triggers: extractTriggers(description),
          preview: body.slice(0, 600),
        });
      }
    }
  } catch {
    // Do not fail catalog discovery if release-agent/skill/SKILL.md is absent or inaccessible
  }

  skills.sort((a, b) => a.name.localeCompare(b.name));

  // 3. Discover .github/agents/*.agent.md
  const agentsDir = path.join(workspaceRoot, '.github', 'agents');
  if (fsSync.existsSync(agentsDir)) {
    const entries = await fs.readdir(agentsDir, { withFileTypes: true });
    for (const entry of entries) {
      if (!entry.isFile() || !entry.name.endsWith('.agent.md')) continue;
      const agentFile = path.join(agentsDir, entry.name);
      try {
        const raw = await fs.readFile(agentFile, 'utf8');
        const { attributes, body } = parseFrontmatter(raw);
        const fallbackName = entry.name.replace(/\.agent\.md$/, '');
        agents.push({
          name: attributes.name || fallbackName,
          fileName: entry.name,
          path: agentFile,
          description: attributes.description || '',
          userInvokable: attributes['user-invokable'] !== false,
          preview: body.slice(0, 600),
        });
      } catch {
        // Ignore unreadable agent specs
      }
    }
  }

  agents.sort((a, b) => a.name.localeCompare(b.name));

  return { skills, agents };
}

export async function readSkillOrAgentDetail(workspaceRoot, kind, name) {
  const { skills, agents } = await discoverWorkspaceCatalog(workspaceRoot);
  const collection = kind === 'agent' ? agents : skills;
  const match = collection.find((item) => item.name === name || item.folder === name);
  if (!match) return null;
  const content = await fs.readFile(match.path, 'utf8');
  return { ...match, content };
}
