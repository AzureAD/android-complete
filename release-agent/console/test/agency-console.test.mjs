import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { WORKSPACE_ROOT, RELEASE_AGENT_ROOT, RUNS_ROOT } from '../src/config.mjs';
import { parseFrontmatter, discoverWorkspaceCatalog } from '../src/skills.mjs';
import { parseAgencyToml } from '../src/mcp-inspector.mjs';
import {
  buildAcpPromptText,
  buildScopedSkillRunPrompt,
  extractGeneratedReportPath,
} from '../src/acp-bridge.mjs';
import { renderMarkdown } from '../public/markdown.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

test('config resolves WORKSPACE_ROOT, RELEASE_AGENT_ROOT, and RUNS_ROOT relative to console/', () => {
  const expectedWorkspace = path.resolve(__dirname, '..', '..', '..');
  const expectedReleaseAgent = path.resolve(__dirname, '..', '..');
  assert.equal(WORKSPACE_ROOT, expectedWorkspace);
  assert.equal(RELEASE_AGENT_ROOT, expectedReleaseAgent);
  assert.equal(RUNS_ROOT, path.join(expectedWorkspace, '.release-runs'));
});

test('parseFrontmatter parses YAML attributes and body', () => {
  const md = `---\nname: s360-reporter\ndescription: "Generate S360 weekly reports"\nuser-invokable: false\n---\n\n# Body Title`;
  const parsed = parseFrontmatter(md);
  assert.equal(parsed.attributes.name, 's360-reporter');
  assert.equal(parsed.attributes.description, 'Generate S360 weekly reports');
  assert.equal(parsed.attributes['user-invokable'], false);
  assert.match(parsed.body, /# Body Title/);
});

test('discoverWorkspaceCatalog finds skills and agents in WORKSPACE_ROOT and handles missing release-agent/skill', async () => {
  const catalog = await discoverWorkspaceCatalog(WORKSPACE_ROOT);
  assert.ok(catalog.skills.length >= 20, `Expected >=20 skills, got ${catalog.skills.length}`);
  assert.ok(catalog.skills.some((s) => s.name === 's360-reporter'));
  assert.ok(catalog.skills.some((s) => s.name === 'kusto-analyst'));
  assert.ok(catalog.skills.some((s) => s.name === 'release-monitoring-report'));
  assert.ok(catalog.agents.length >= 5, `Expected >=5 agents, got ${catalog.agents.length}`);

  // Verify graceful behavior when release-agent/skill/SKILL.md is absent
  const scratchWs = path.join(__dirname, '.scratch-catalog-ws');
  const skillDir = path.join(scratchWs, '.github', 'skills', 'sample-skill');
  await fs.mkdir(skillDir, { recursive: true });
  await fs.writeFile(
    path.join(skillDir, 'SKILL.md'),
    '---\nname: sample-skill\ndescription: "Sample test skill"\n---\n# Sample\n',
    'utf8'
  );
  try {
    const miniCatalog = await discoverWorkspaceCatalog(scratchWs);
    assert.equal(miniCatalog.skills.length, 1);
    assert.equal(miniCatalog.skills[0].name, 'sample-skill');
    assert.equal(miniCatalog.agents.length, 0);
  } finally {
    await fs.rm(scratchWs, { recursive: true, force: true });
  }
});

test('parseAgencyToml parses [mcps.builtins] from android-complete agency.toml', async () => {
  const raw = await fs.readFile(path.join(WORKSPACE_ROOT, 'agency.toml'), 'utf8');
  const servers = parseAgencyToml(raw);
  const types = servers.map((s) => s.config?.type || s.name);
  for (const expected of ['ado', 'es-chat', 'workiq', 'm365-user', 's360-breeze', 'kusto', 'icm']) {
    assert.ok(types.includes(expected), `Missing expected MCP server type ${expected}`);
  }
  const ado = servers.find((s) => (s.config?.type || s.name) === 'ado');
  assert.equal(ado.config.organization, 'IdentityDivision');
});

test('renderMarkdown escapes unsafe HTML while rendering code blocks and tables', () => {
  const html = renderMarkdown('# Hello <script>alert(1)</script>\n\n```js\nconst x = 1;\n```');
  assert.ok(!html.includes('<script>'));
  assert.ok(html.includes('&lt;script&gt;'));
  assert.ok(html.includes('code-block'));
});

test('buildAcpPromptText and buildScopedSkillRunPrompt preserve native slash commands and guardrails', () => {
  const cmds = [{ name: 's360-reporter' }, { name: 'kusto-analyst' }];

  assert.equal(
    buildAcpPromptText({ text: 'how do I invoke you?', skill: 's360-reporter', availableCommands: cmds }),
    '/s360-reporter how do I invoke you?'
  );
  assert.equal(
    buildAcpPromptText({ text: '', skill: 's360-reporter', availableCommands: cmds }),
    '/s360-reporter'
  );
  assert.equal(
    buildAcpPromptText({ text: '/s360-reporter quick S360', skill: null, availableCommands: cmds }),
    '/s360-reporter quick S360'
  );

  const scoped = buildScopedSkillRunPrompt({
    skill: 'release-monitoring-report',
    prompt: 'Generate rollout report before prod_25_play_store',
    releaseId: '2026-12',
    phase: 'monitor',
    step: 'prod_25_play_store',
    contextSummary: 'Release: 2026-12 | CCD: 2026-12-09\nSelected Step: monitor.prod_25_play_store',
  });
  assert.ok(scoped.startsWith('/release-monitoring-report '));
  assert.match(scoped, /Operate READ-ONLY by default/);
  assert.match(scoped, /Do NOT print full release status tables/);
  assert.match(scoped, /console-action/);
  assert.match(scoped, /NEVER instruct the user to run `python -m orchestrator\.cli/);
  assert.match(scoped, /\/api\/releases\/2026-12\/unblock/);
  assert.match(scoped, /step=monitor\.prod_25_play_store/);
  assert.match(scoped, /Release: 2026-12 \| CCD: 2026-12-09/);
});

test('extractGeneratedReportPath finds Windows, URL, and relative HTML paths', () => {
  assert.equal(
    extractGeneratedReportPath('Wrote report to C:\\Users\\pedroro\\android-release-reports\\dec-2026.html successfully.'),
    'C:\\Users\\pedroro\\android-release-reports\\dec-2026.html'
  );
  assert.equal(
    extractGeneratedReportPath('Available at https://example.com/reports/rollout-25.html now.'),
    'https://example.com/reports/rollout-25.html'
  );
  assert.equal(
    extractGeneratedReportPath('Updated C:\\repos\\android-complete\\release-agent\\console\\public\\index.html cleanly.'),
    null
  );
  assert.equal(
    extractGeneratedReportPath(
      'Edited C:\\repos\\android-complete\\release-agent\\console\\public\\index.html and wrote C:\\Users\\pedroro\\android-release-reports\\2026-12-07-rollout-bake_prod_5.html'
    ),
    'C:\\Users\\pedroro\\android-release-reports\\2026-12-07-rollout-bake_prod_5.html'
  );
  assert.equal(extractGeneratedReportPath('No HTML report generated in this summary.'), null);
});
