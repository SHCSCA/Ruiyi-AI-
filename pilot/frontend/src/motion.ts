import { ref, type Directive } from 'vue'

export const reduced = matchMedia('(prefers-reduced-motion: reduce)')
export const message = ref('')
export const toastId = ref(0)
let timer: number
export function toast(text:string) {
  clearTimeout(timer)
  message.value=text
  toastId.value++
  timer=window.setTimeout(()=>{message.value=''},2200)
}

// Read sizes only from the observer. Switching tabs needs no layout read.
const disposers=new WeakMap<HTMLElement,()=>void>()
export const vSlide:Directive<HTMLElement> = {
  mounted(root) {
    const widths=new Map<Element,number>()
    let ready=false
    function place() {
      const buttons=Array.from(root.children)
      const current=buttons.findIndex(b=>b.matches('[aria-current=page],[aria-pressed=true]'))
      if(current<0){root.removeAttribute('data-placed');return}
      if(buttons.some(b=>!widths.get(b)))return
      const width=widths.get(buttons[current])!
      const left=buttons.slice(0,current).reduce((x,b)=>x+widths.get(b)!,0)
      root.style.setProperty('--slide-x',left+'px')
      root.style.setProperty('--slide-w',String(width/100))
      root.dataset.placed='yes'
      if(!ready)requestAnimationFrame(()=>requestAnimationFrame(()=>{root.dataset.smooth='yes'}))
      ready=true
    }
    const resize=new ResizeObserver(entries=>{
      for(const e of entries) widths.set(e.target,e.borderBoxSize[0].inlineSize)
      place()
    })
    function watchChildren(){
      widths.clear()
      resize.disconnect()
      for(const node of root.children)resize.observe(node,{box:'border-box'})
    }
    const changes=new MutationObserver(records=>{
      if(records.some(r=>r.type==='childList'&&r.target===root))watchChildren()
      place()
    })
    watchChildren()
    changes.observe(root,{subtree:true,childList:true,attributeFilter:['aria-current','aria-pressed']})
    disposers.set(root,()=>{changes.disconnect();resize.disconnect()})
  },
  beforeUnmount(root){disposers.get(root)?.();disposers.delete(root)},
}

const installed=new WeakSet<HTMLDialogElement>()
function manage(panel:HTMLDialogElement) {
  if(installed.has(panel)||panel.classList.contains('motion-drawer'))return
  installed.add(panel)
  const finish=panel.close.bind(panel)
  const show=panel.showModal.bind(panel)
  let closing:number|undefined
  function cancelExit(){
    window.clearTimeout(closing)
    closing=undefined
    delete panel.dataset.exiting
  }
  panel.showModal=()=>{
    cancelExit()
    if(!panel.open)show()
  }
  panel.close=(result?:string)=>{
    if(!panel.open||closing!=null)return
    if(reduced.matches||!panel.isConnected){finish(result);return}
    panel.dataset.exiting='yes'
    closing=window.setTimeout(()=>{finish(result);cancelExit()},150)
  }
  panel.addEventListener('cancel',e=>{
    if(!e.defaultPrevented){
      e.preventDefault()
      panel.close()
    }
  })
  let down=false
  const outside=(event:MouseEvent)=> {
    if(event.target!==panel)return false
    const box=panel.getBoundingClientRect()
    return event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom
  }
  panel.addEventListener('pointerdown',e=>{down=outside(e)})
  panel.addEventListener('click',e=>{
    if(!down||!outside(e)||closing!=null)return
    down=false
    const button=panel.querySelector<HTMLButtonElement>('button[aria-label="关闭"]')
    if(button)button.click()
    else panel.dispatchEvent(new Event('cancel',{cancelable:true}))
  })
}

export function installMotion() {
  document.addEventListener('beforetoggle',event=>{
    if(event.target instanceof HTMLDialogElement)manage(event.target)
  },true)
  // Older browsers do not implement dialog beforetoggle.
  const observer=new MutationObserver(changes=>{
    for(const change of changes)if(change.target instanceof HTMLDialogElement)manage(change.target)
  })
  observer.observe(document.documentElement,{subtree:true,attributeFilter:['open']})
}
