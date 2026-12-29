import { onBeforeUnmount, ref, watch } from 'vue'

/** Keep the form mounted until a pending close or navigation is explicitly confirmed. */
export function useEditGuard(dirty:()=>boolean,locked:()=>boolean=()=>false) {
  const asking=ref(false)
  let pending:(()=>void)|null=null
  function keep(){
    asking.value=false
    pending=null
  }
  function discard(){
    const action=pending
    keep()
    action?.()
  }
  function guard(action:()=>void){
    if(locked())return
    if(!dirty()){keep();action();return}
    pending=action
    asking.value=true
  }
  function unload(event:BeforeUnloadEvent){
    event.preventDefault()
    event.returnValue=true
  }
  watch(dirty,value=>{
    if(value)window.addEventListener('beforeunload',unload)
    else{window.removeEventListener('beforeunload',unload);keep()}
  },{immediate:true})
  onBeforeUnmount(()=>window.removeEventListener('beforeunload',unload))
  return {asking,guard,discard,keep}
}
