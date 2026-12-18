// Instrument browser fetch at the boundaries of the production upload module.
window.startUploadBench = async function ({mode, cut}) {
  const {uploadVideoInChunks} = await import('/src/chunkUpload.js')
  const file = document.querySelector('#bench-file').files[0]
  const original = window.fetch.bind(window)
  const controller = new AbortController()
  let release
  const gate = new Promise(resolve => { release = resolve })
  const state = window.benchState = {sent: [], initialized: [], completed: [], statuses: [],
    confirmed: 0, resumed: 0, failedNetwork: 0, blockedMerge: false, finished: false, error: null}
  window.releaseBenchGate = release
  window.cancelBench = () => controller.abort()
  window.fetch = async (url, options = {}) => {
    const path = new URL(url, location.href).pathname
    if (path.endsWith('/upload-chunk')) {
      const index = Number(options.body.get('chunkIndex'))
      if ((mode === 'reload' || mode === 'offline') && index >= cut) await gate
      state.sent.push(index)
      try { return await original(url, options) }
      catch (error) { state.failedNetwork++; throw error }
    }
    if (mode === 'race' && path.endsWith('/complete-upload')) {
      state.blockedMerge = true
      await gate
    }
    const response = await original(url, options)
    if (path.endsWith('/init-upload') && response.ok) {
      state.initialized.push((await response.clone().json()).data)
    }
    if (path.endsWith('/upload-status')) state.statuses.push(response.status)
    if (path.endsWith('/complete-upload') && response.ok) {
      state.completed.push((await response.clone().json()).data.id)
      if (mode === 'lost_ack') throw new TypeError('benchmark suppressed committed merge response')
    }
    return response
  }
  uploadVideoInChunks(file, progress => {
    state.confirmed = progress.completedChunks
    state.resumed = progress.resumedChunks
  }, controller.signal).then(media => { state.media = media.id })
    .catch(error => { state.error = error.message })
    .finally(() => { state.finished = true })
}

