import { api, ApiError } from '../api'
import { publicationHeld, useOps } from './context'

interface Published {
  release_id:number
  query_id?:string
  total?:number
  page_size?:number
}

export function versionOnly(next:string,previous:string){
  if(!next||!previous)return false
  const a=new URL(next,location.origin),b=new URL(previous,location.origin)
  if(a.searchParams.get('release_id')===b.searchParams.get('release_id'))return false
  a.searchParams.delete('release_id')
  b.searchParams.delete('release_id')
  return a.href===b.href
}

/** A new publication needs a new paging token. Keep the old page visible while
 * obtaining it, then fetch the same page number or the new last page. */
export async function readPublished<T extends Published>(url:string,signal:AbortSignal):Promise<T> {
  const target=new URL(url,location.origin)
  const params=target.searchParams
  const release=params.get('release_id')
  const get=async()=>{
    const data=await api<T>(target.href,{signal})
    if(String(data.release_id)!==release || (params.has('query_id')&&params.get('query_id')!==data.query_id)){
      throw new ApiError(409,'数据已更新，请刷新后重查。')
    }
    return data
  }
  try{
    const page=Number(params.get('page'))
    if(page>1 && !params.has('query_id')){
      params.set('page','1')
      const first=await get()
      if(!first.query_id || !first.page_size || first.total==null || first.total<=first.page_size)return first
      params.set('page',String(Math.min(page,Math.ceil(first.total/first.page_size))))
      params.set('query_id',first.query_id)
    }
    return await get()
  }catch(error){
    // A read racing a publication can advance the context. A same-version
    // conflict stays visible and requires an explicit refresh.
    const ops=useOps()
    if(error instanceof ApiError && error.status===409 && !signal.aborted &&
        !publicationHeld() && String(ops.range.release_id)===release){
      try{await ops.refresh()}catch{/* Report the original request failure. */}
    }
    throw error
  }
}
