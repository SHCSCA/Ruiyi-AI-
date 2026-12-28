// One queue shared by the matrix, navigation, ad tables and entity search.
const waiting = new Set<() => void>()
let active = 0
function pump() {
  while (active < 2 && waiting.size) {
    const run = waiting.values().next().value!
    waiting.delete(run)
    active++
    run()
  }
}
export function enqueue(start: (release:()=>void)=>void, zoom=false) {
  let closed = false
  const release = () => {
    if (closed) return
    closed = true
    if (!waiting.delete(run)) active--
    pump()
  }
  function run() { start(release) }
  if (zoom) {
    const rest = Array.from(waiting)
    waiting.clear()
    waiting.add(run)
    rest.forEach(job=>waiting.add(job))
  } else waiting.add(run)
  pump()
  return release
}
