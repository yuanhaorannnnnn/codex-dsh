import { chmod, lstat, unlink } from 'node:fs/promises'
import { createServer } from 'node:net'
import { dirname } from 'node:path'

export const name = 'codex-dsh-local-bridge'
export const inject = ['connection', 'typertGateway', 'sessionQuery', 'webApp', 'permissionPresets', 'sessionController', 'workingDirectory', 'configEditor', 'agents']

const taskPattern = /^[0-9a-f]{32}$/
const bridgeRequest = /^(start-[0-9a-f]{32}|send-[0-9a-f]{64})$/
const sessionPattern = /^session-(?:codex-[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/
const presets = new Set(['read-only', 'workspace-write'])

function sessionStatus(state, events) {
  const end = events.findLast(event => event.type === 'turn/end')
  const result = {
    status: 'idle',
    pending_input: state.pendingInput,
    queued: state.queue?.length ?? null,
  }
  if (state.pendingInput.includes('approval')) result.status = 'waiting_approval'
  else if (state.pendingInput.length) result.status = 'waiting_input'
  else if (state.running) result.status = 'running'
  else if (result.queued > 0) result.status = 'queued'
  else if (end?.data.reason.kind === 'aborted') result.status = 'stopped'
  else if (end?.data.reason.kind === 'completed') {
    result.status = 'completed'
    const message = events.findLast(event => (
      event.type === 'assistant/message' && event.seq < end.seq &&
      event.data.turn === end.data.turn && !event.data.interrupted
    ))
    const body = message?.data.message.content
      .filter(part => part.type === 'text')
      .map(part => part.text).join('')
    if (body !== undefined) {
      result.result = body.slice(0, 12000)
      result.result_truncated = body.length > 12000
    }
  } else if (end) {
    result.status = 'failed'
    result.reason = end.data.reason.kind
  }
  return result
}

function attachedStatus(state, events, inheritedEventCount, ownsRequest) {
  const queue = state.queue?.filter(item => ownsRequest(item.rpcId)) ?? []
  const inbox = { 'next-turn': [], 'next-step': [] }
  let turn = []
  let belongs = false
  let shared = false
  let result = { status: 'idle', pending_input: [], queued: queue.length }
  for (const event of events) {
    const isOwnEvent = event.seq >= inheritedEventCount
    switch (event.type) {
      case 'agent/inbox/spliced': {
        const { target, start, removedCount, inserted, outcome } = event.data
        const admitted = inserted.map(message => isOwnEvent && message.source.kind === 'user' && ownsRequest(message.source.rpcId))
        if (admitted.some(Boolean)) result = { status: 'queued', pending_input: [], queued: queue.length }
        const removed = inbox[target].splice(start, removedCount ?? 0, ...admitted)
        if (outcome === 'canceled' && removed.some(Boolean)) {
          result = { status: 'stopped', pending_input: [], queued: queue.length }
        } else if (turn.length && !inserted.length && outcome !== 'canceled') {
          // Claim precedes model setup, so a failed setup might never append user/message.
          belongs ||= removed.some(Boolean)
          shared ||= removed.some(value => !value)
        }
        break
      }
      case 'turn/start':
        turn = [event]
        belongs = false
        shared = false
        break
      case 'user/message':
        if (!turn.length || event.data.source.kind === 'runtime-context') break
        if (isOwnEvent && event.data.source.kind === 'user' && ownsRequest(event.data.source.rpcId)) belongs = true
        else shared = true
        break
      case 'assistant/message':
        if (turn.length) turn.push(event)
        break
      case 'turn/end':
        if (belongs) {
          const end = sessionStatus({ running: false, pendingInput: [], queue: [] }, [...turn, event])
          if (shared) {
            delete end.result
            delete end.result_truncated
            end.shared_turn = true
          }
          result = { ...end, queued: queue.length }
        }
        turn = []
        belongs = false
        break
    }
  }
  if (queue.length) return { status: 'queued', pending_input: [], queued: queue.length }
  if (state.running && belongs && !shared) return sessionStatus({ ...state, queue }, [])
  if (state.running && belongs) return { status: 'running', pending_input: [], queued: 0, shared_turn: true }
  return result
}

export function apply(ctx, config) {
  const { socketPath } = config
  // Retain the tool scope of existing read-only delegations.
  const readOnlyTools = new Set(['read', 'glob', 'grep'])
  ctx.on('tools/pre-execute', (execution, next) => {
    const session = execution.agent?.session
    if (session?.id?.startsWith('session-codex-') &&
        ctx.permissionPresets.current(session) === 'read-only' &&
        !readOnlyTools.has(execution.name)) {
      return Promise.resolve({ kind: 'deny', reason: 'Read-only delegation permits read, glob, and grep' })
    }
    return next()
  }, { prepend: true })
  const peer = ctx.connection.createPeer({ principal: { kind: 'owner' }, interactions: 'none' })
  const invoke = (method, request, namespace = 'session') => ctx.typertGateway.invoke({
    namespace, method, args: { request }, peer, signal: AbortSignal.timeout(8000),
  })
  const inFlight = new Set()

  async function attachedScope(sessionId, message) {
    const observation = await ctx.sessionQuery.observeSession(sessionId, { signal: AbortSignal.timeout(8000) })
    try {
      if (observation.header.id !== sessionId || !observation.header.cwd || observation.header.origin === 'subagent') {
        throw new Error('DSH target must be an existing main session')
      }
      const projections = observation.projections?.values
      const workspace = projections?.workingDirectory
      const preset = projections?.permissions?.currentValue
      if (typeof workspace !== 'string' || typeof preset !== 'string' || !preset) {
        throw new Error('DSH session workspace or permission preset could not be confirmed')
      }
      if (message.cwd !== undefined && message.cwd !== workspace) throw new Error('DSH workspace differs from the requested workspace')
      if (message.preset !== undefined && message.preset !== preset) throw new Error('DSH permission preset differs from the requested preset')
      return { workspace, preset }
    } finally {
      observation[Symbol.dispose]()
    }
  }

  async function status(sessionId, state, ownsRequest) {
    const { events, inheritedEventCount } = await ctx.sessionQuery.readSession(sessionId)
    const observed = events.filter(event => event.seq <= state.cursor)
    return ownsRequest
      ? attachedStatus(state, observed, inheritedEventCount, ownsRequest)
      : sessionStatus(state, observed)
  }

  // Match the native composer's plain Enter for main sessions. Read the
  // effective Host config every time so changes apply without reloading.
  function busyEnterPreference() {
    const entry = ctx.configEditor.entries().find(row => row.options.id === 'ui-conversation')
    const field = entry?.fiber?.effectiveConfig?.busyEnter
    const preferred = field?.get?.() ?? field
    return preferred === 'steer' ? 'steer' : 'queue'
  }

  async function handle(message) {
    if (message.action === 'probe') return {
      connected: true, prompt_enabled: true, attach_enabled: true, busy_enter: busyEnterPreference(), presets: [...presets],
    }
    if (message.action !== 'attach' && (typeof message.task !== 'string' || !taskPattern.test(message.task))) {
      throw new Error('Invalid delegation task ID')
    }
    const attached = message.session_id !== undefined
    if (message.action === 'attach' && !attached) throw new Error('Existing DSH session ID required')
    const sessionId = attached ? message.session_id : `session-codex-${message.task}`
    if (typeof sessionId !== 'string' || !sessionPattern.test(sessionId)) throw new Error('Invalid DSH session ID')
    const session = { sessionId }
    const url = new URL(ctx.webApp.getAdvertisedUrl())
    url.searchParams.set('codexSession', sessionId)
    const link = { session_id: sessionId, web_url: url.href }
    if (message.action === 'attach') return { ...link, ...await attachedScope(sessionId, message) }

    const scopedRequest = new RegExp(`^(start-${message.task}|send-${message.task}-[0-9a-f]{64})$`)
    const ownsRequest = request => typeof request === 'string' && scopedRequest.test(request)
    if (message.action === 'status') {
      const state = await invoke('state', session)
      return { ...link, ...await status(sessionId, state, attached ? ownsRequest : undefined) }
    }
    if (inFlight.has(sessionId)) throw new Error('DSH command in progress; check status before retrying')
    inFlight.add(sessionId)
    try {
      switch (message.action) {
        case 'create': {
          if (attached) throw new Error('Existing DSH session cannot be created')
          if (typeof message.cwd !== 'string' || !presets.has(message.preset)) throw new Error('Invalid workspace or preset')
          const created = await invoke('create', { ...session, cwd: message.cwd })
          if (created.sessionId !== sessionId) throw new Error('DSH did not confirm the requested session')
          const permission = await invoke('set', { ...session, preset: message.preset }, 'permissionPresets')
          if (permission.currentValue !== message.preset) throw new Error('DSH did not confirm the permission preset')
          return link
        }
        case 'send': {
          if (!(attached ? ownsRequest(message.request) : bridgeRequest.test(message.request)) || typeof message.text !== 'string' ||
              !message.text.trim() || Buffer.byteLength(message.text) > 16000) throw new Error('Invalid prompt')
          if (attached) {
            if (typeof message.cwd !== 'string' || typeof message.preset !== 'string') throw new Error('Expected DSH workspace and preset required')
            await attachedScope(sessionId, message)
          }
          const resolved = await ctx.sessionController.resolveAgent(sessionId)
          if ('error' in resolved || ctx.permissionPresets.current(resolved.agent.session) !== message.preset) {
            throw new Error('DSH permission preset could not be confirmed')
          }
          if (ctx.workingDirectory.get(resolved.agent.session) !== message.cwd) {
            throw new Error('DSH workspace changed in Web')
          }
          const mode = resolved.agent.status === 'running' ? busyEnterPreference() : 'queue'
          await invoke('prompt', {
            ...session, requestId: message.request, mode,
            content: [{ type: 'text', text: message.text }],
          })
          return { ...link, accepted: true, mode }
        }
        case 'stop': {
          const state = await invoke('state', session)
          let removed = 0
          for (const item of state.queue ?? []) {
            if (attached ? ownsRequest(item.rpcId) : bridgeRequest.test(item.rpcId)) {
              try {
                await invoke('updateQueue', { ...session, itemId: item.id, action: { kind: 'remove' } })
                removed += 1
              } catch (error) {
                if (error?.code !== 'session/queue-item-not-found') throw error
              }
            }
          }
          const current = await invoke('state', session)
          if (attached) {
            const scoped = await status(sessionId, current, ownsRequest)
            if (!['running', 'waiting_approval', 'waiting_input'].includes(scoped.status)) return { ...link, ...scoped, removed }
            const agent = ctx.agents.get(sessionId)
            // No await between the cursor check and the synchronous controller cancellation.
            if (!scoped.shared_turn && agent?.status === 'running' && agent.session.seq - 1 === current.cursor) {
              ctx.sessionController.cancel(session)
              return { ...link, status: 'stop_requested', queued: scoped.queued, removed }
            }
            return { ...link, ...scoped, removed, stop_unavailable: 'Stop the active turn in DSH Web' }
          }
          if (current.running) {
            await invoke('cancel', session)
            return { ...link, status: 'stop_requested', queued: current.queue?.length ?? null }
          }
          return { ...link, ...await status(sessionId, current) }
        }
        default:
          throw new Error('Unknown DSH control action')
      }
    } finally {
      inFlight.delete(sessionId)
    }
  }

  const server = createServer(connection => {
    connection.setEncoding('utf8')
    connection.setTimeout(10000, () => connection.destroy())
    connection.on('error', () => connection.destroy())
    let input = ''
    connection.on('data', async chunk => {
      input += chunk
      if (Buffer.byteLength(input) > 100000) { connection.destroy(); return }
      const newline = input.indexOf('\n')
      if (newline < 0) return
      connection.removeAllListeners('data')
      try {
        const value = await handle(JSON.parse(input.slice(0, newline)))
        connection.end(JSON.stringify({ ok: true, value }) + '\n')
      } catch (error) {
        const code = typeof error?.code === 'string' && /^[\w/-]+$/.test(error.code) ? error.code : undefined
        const message = error?.constructor === Error ? error.message : (code ?? 'DSH Host rejected the command')
        connection.end(JSON.stringify({ ok: false, error: message }) + '\n')
      }
    })
  })

  // The parent must be private; socket permissions alone leave a race during bind.
  ctx.effect(async () => {
    const parent = await lstat(dirname(socketPath))
    if (!parent.isDirectory() || parent.uid !== process.getuid() || (parent.mode & 0o077) !== 0) {
      throw new Error('Bridge socket parent must be a private directory owned by the DSH user')
    }
    await new Promise((resolve, reject) => {
      server.once('error', reject)
      server.listen(socketPath, resolve)
    })
    await chmod(socketPath, 0o600)
    return async () => {
      await new Promise(resolve => server.close(resolve))
      await unlink(socketPath).catch(error => { if (error.code !== 'ENOENT') throw error })
    }
  }, 'codex-dsh: local bridge')
}
