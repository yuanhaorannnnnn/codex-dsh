window.__ModuleLoader__.load({
  id: 'codex-dsh-local-bridge',
  factory() {
    return {
      inject: ['sessions', 'uiWorkspace'],
      apply(ctx) {
        const url = new URL(window.location.href)
        const sessionId = url.searchParams.get('codexSession')
        if (!/^session-(?:codex-(?:review-)?[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/.test(sessionId)) return

        ctx.effect(() => {
          const list = ctx.sessions.list
          let opened = false
          const openWhenLoaded = () => {
            if (opened || !list.getSnapshot().byId[sessionId]) return
            opened = true
            ctx.uiWorkspace.openSession(sessionId)
          }
          const unsubscribe = list.subscribe(openWhenLoaded)
          openWhenLoaded()
          return unsubscribe
        }, 'codex-dsh: open linked session')
      },
    }
  },
})
