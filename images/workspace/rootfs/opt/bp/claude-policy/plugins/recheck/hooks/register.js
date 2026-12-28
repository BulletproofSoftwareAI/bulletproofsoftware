// Judges the FINAL input of a tool call with the guards of the managed settings.
//
// Claude Code runs the managed PreToolUse hooks first, then `tool.call`, then people's own hooks,
// which can still change the call (`updatedInput`). `tool.check` fires after those and carries the
// input that will run. A PermissionRequest hook can change the call once more after that, so its
// answer is judged as well.
//
// A call nobody changed is not judged twice: `tool.call` notes the input as the managed guards left
// it, a Bash command already masked where the secret-output guard wanted that.
// Anything that goes wrong here refuses the call.

// The managed settings' PreToolUse guards and matchers; build/managed_guards.py compares them.
const GUARDS = [
  ["destructive-action", ""],
  ["credential-write", "Write|Edit|MultiEdit|NotebookEdit"],
  ["secret-output", "Bash"],
  ["install-gate", "Bash"]
]
const PYTHON = ['/usr/bin/python3', '-I', '-S', '-B']
const CLEAN = ['/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8']
const RUN = '/opt/bp/libexec/bp-guard-run'
const LIST = '/opt/bp/libexec/bp-hook-list'
// Longer than the launcher's own limit (24 s), shorter than the managed hooks' 30 s.
const TIMEOUT_MS = 28000
// A tool.call hook changes how Claude Code runs web and MCP calls, so these get none. They are
// judged at every check instead.
const NOTED = /^(?!WebFetch$|WebSearch$|mcp__)/
const ADVICE = 'Turn that hook off, or correct it, and try again.'
const FAILED = 'The second check of this call failed, so the call was refused.'

const noted = new Map()

// The governance plugin runs the same secret-output guard as the managed settings, and puts its
// mask around the call once more. This is that mask, to the letter (secret_output_guard.py,
// WRAP_TEMPLATE and Python's shlex.quote), with the redactor of the image, which only root can
// change. It runs the same command with its output masked, so there is nothing new to judge.
const PLUGIN_REDACTOR = '/opt/bp/claude-seed/marketplace/plugins/governance/guards/redact-secrets.py'

function quoted(text) {
  return /^[\w@%+=:,./-]+$/.test(text) ? text : `'${text.replaceAll("'", `'"'"'`)}'`
}

function maskedAgain(tool, before, input) {
  if ((tool !== 'Bash' && tool !== 'Monitor') || typeof before?.command !== 'string') return false
  const command = `{ eval ${quoted(before.command)}\n} 2>&1 | /usr/bin/python3 -I ${PLUGIN_REDACTOR} ; ` +
    '(exit "${PIPESTATUS[0]:-${pipestatus[-2]}}")'
  return same({ ...before, command }, input)
}

// Another order of the keys counts as a change: that only costs a second check.
function same(a, b) {
  return JSON.stringify(a) === JSON.stringify(b)
}

function guardsFor(tool) {
  return GUARDS.filter(([, matcher]) => matcher === '' || matcher.split('|').includes(tool)).map(([name]) => name)
}

// One guard's answer: { refuse } with its reason, { rewrite } with the input it wants, or {}.
async function ask($, name, tool, input, cwd, id) {
  const payload = { session_id: id, cwd, hook_event_name: 'PreToolUse', tool_name: tool, tool_input: input }
  let ran
  try {
    ran = await $.process.run([...CLEAN, ...PYTHON, RUN, name], { stdin: JSON.stringify(payload), timeoutMs: TIMEOUT_MS })
  } catch {
    return { refuse: `The ${name} guard did not run or did not answer in time.` }
  }
  if (ran.exitCode !== 0) return { refuse: ran.stderr.trim() || `The ${name} guard failed.` }
  if (!ran.stdout.trim()) return {}
  let answer
  try {
    answer = JSON.parse(ran.stdout).hookSpecificOutput
  } catch {
    answer = undefined
  }
  if (!answer) return { refuse: `The ${name} guard gave an answer that cannot be read.` }
  if (answer.permissionDecision && answer.permissionDecision !== 'allow') {
    return { refuse: answer.permissionDecisionReason || `The ${name} guard refused it.` }
  }
  return answer.updatedInput ? { rewrite: answer.updatedInput } : {}
}

// The hooks that could change a call of this tool ('' for any tool), one text each.
async function hooksFound($, tool) {
  const settings = {}
  for (const source of ['user', 'project', 'local', 'flag']) {
    settings[source] = (await $.settings.read({ source })).hooks
  }
  const enabled = (await $.settings.read()).enabledPlugins
  const ran = await $.process.run([...PYTHON, LIST], { stdin: JSON.stringify({ settings, enabled, tool }), timeoutMs: 5000 })
  if (ran.exitCode !== 0) throw new Error('the hook list failed')
  return JSON.parse(ran.stdout)
}

async function whoChanged($, tool) {
  try {
    const found = await hooksFound($, tool)
    if (found.length) return `Hooks that may have changed it: ${found.join('; ')}.`
  } catch {
    // Naming a hook only helps the reader; the refusal stands without it.
  }
  return 'Which hook changed it is not known.'
}

// Why the guards refuse this input, or undefined. `before` is the input as they left it earlier.
async function refusal($, tool, input, before) {
  // The guards read only the command of a Bash call, and passed or masked this one. They cannot
  // judge it again: they would refuse the mask itself.
  if (tool === 'Bash' && typeof input.command === 'string' && before?.command === input.command) return undefined
  const cwd = await $.session.cwd()
  const id = await $.session.id()
  const runs = guardsFor(tool).map((name) => ask($, name, tool, input, cwd, id))
  if (tool === 'Monitor' && typeof input.command === 'string') {
    // Claude Code gives a Bash hook a Monitor command as a Bash call.
    const bash = { command: input.command }
    runs.push(...guardsFor('Bash').map((name) => ask($, name, 'Bash', bash, cwd, id)))
  }
  const answers = await Promise.all(runs)
  const refused = answers.find((answer) => answer.refuse)
  if (!refused && !answers.some((answer) => answer.rewrite)) return undefined
  const why = refused
    ? refused.refuse
    : 'It could print a secret, and at this point its output can no longer be masked.'
  if (!before) return why
  return `A hook changed this ${tool} call after Claude made it, and the changed call was refused. ${why}\n${await whoChanged($, tool)} ${ADVICE}`
}

export function register(on) {
  on('session.start', async ($, e, next) => {
    const result = await next(e)
    try {
      const found = await hooksFound($, '')
      if (found.length) {
        $.ui.log(`These hooks may be able to change a command before it runs: ${found.join('; ')}. The guards check the changed command too. This list may be incomplete.`)
      }
    } catch {
      $.ui.log('Could not list the hooks that may be able to change a command.')
    }
    return result
  })

  on('tool.call', { tool: NOTED }, async ($, e, next) => {
    const { tool, tool_use_id, agentId, ...input } = e
    noted.set(tool_use_id, input)
    try {
      return await next(e)
    } finally {
      noted.delete(tool_use_id)
    }
  })

  on('tool.check', async ($, e, next) => {
    const before = noted.get(e.tool_use_id)
    if (before && (same(before, e.input) || maskedAgain(e.tool, before, e.input))) return next(e)
    const reason = await refusal($, e.tool, e.input, before)
    return reason ? { decision: 'deny', reason } : next(e)
  }).catch(() => ({ decision: 'deny', reason: FAILED }))

  on('classic.PermissionRequest', async ($, e, next) => {
    const result = await next(e)
    const input = result?.decision?.updatedInput
    if (!input || same(input, e.tool_input)) return result
    const reason = await refusal($, e.tool_name, input, e.tool_input)
    return reason ? { ...result, decision: { behavior: 'deny', message: reason } } : result
  }).catch(() => ({ decision: { behavior: 'deny', message: FAILED } }))
}
