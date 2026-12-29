import { onScopeDispose, ref } from 'vue'
import { reduced } from '../motion'

// A closing row remains in flow until it finishes fading. No reads of table geometry.
export function useRowCollapse() {
  const closing=ref(new Set<string>())
  const timers=new Map<string,number>()
  function cancel(key:string) {
    const timer=timers.get(key)
    if(timer!=null)window.clearTimeout(timer)
    timers.delete(key)
    closing.value.delete(key)
  }
  function collapse(key:string,finish:()=>void) {
    cancel(key)
    if(reduced.matches){finish();return}
    closing.value.add(key)
    timers.set(key,window.setTimeout(()=>{
      cancel(key)
      finish()
    },90))
  }
  onScopeDispose(()=>{for(const key of timers.keys())cancel(key)})
  return {closing,cancel,collapse}
}
