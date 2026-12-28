/* A verified group membership is independent of any one customer query. */
(() => {
  'use strict';
  const providers=['openapi','mcp','group'];

  function inScope(product,kids){
    const focus=window.RuiyiFocus;
    if(!product||(!product.child_asin&&!product.parent_asin)||
       focus?.enabled!==true||focus.release_kind!=='focus'||!Array.isArray(kids)||!kids.length||
       kids.length!==new Set(kids).size||!Array.isArray(focus.children)||
       !kids.every(asin=>focus.children.includes(asin)))return false;
    if(product.child_asin&&(kids.length!==1||kids[0]!==product.child_asin))return false;
    if(!product.parent_asin)return true;
    const allowed=focus.pairs?.[product.parent_asin];
    return Array.isArray(allowed)&&kids.every(asin=>allowed.includes(asin));
  }

  function prepare(d,item){
    if(d.ad_type!=='SP'||d.daily_basis!=='whole_group'||item.metrics!==null||item.linked!==true||
       !providers.includes(item.product_source)||!inScope(d.product,item.child_asins))return null;
    const {pacificStamp}=window.PilotTermReport.figures;
    const card=d.days.find(r=>r.day===item.day);
    if(!card?.product_matched||card.product_status!=='captured'||card.product_source!==item.product_source||
       !pacificStamp(card.product_observed_at)||card.product_observed_at.slice(0,10)<item.day)return null;
    const {campaign_id,group_id}=d.term;
    const {product_count,day,product_source}=item;
    const child_asins=[...item.child_asins];
    const proof={day,linked:true,product_source,product_count,child_asins,campaign_id,group_id};
    return {
      valid:()=>inScope(d.product,child_asins),
      message:'当日未取得这条原词的表现。以下仅核对来源组及有权查看的活动操作，不能据此判断该词是否被否定。',
      open(body,show,note){
        const scope={ad_type:'SP',campaign_id,group_id,product_count,child_asins:[...child_asins],shared:product_count>1};
        const dispose=show(body,scope,day,d.published_at,proof);
        if(!dispose&&body.childElementCount===0)body.append(note('未能核实当日来源组，请返回列表重新查询。',true));
        return dispose;
      }
    };
  }

  // Recheck at the product drawer boundary. Never grant this route to a term
  // object or a sibling that appeared only on another day of the period.
  function permits(proof,term,day,published,selected,origin){
    const kids=term.child_asins;
    return proof?.day===day&&proof.linked===true&&providers.includes(proof.product_source)&&
      !term.metrics&&!term.term_id&&proof.campaign_id===term.campaign_id&&proof.group_id===term.group_id&&
      inScope(selected,kids)&&Array.isArray(proof.child_asins)&&kids.length===proof.child_asins.length&&
      Number.isSafeInteger(proof.product_count)&&proof.product_count>=kids.length&&
      proof.product_count===term.product_count&&term.shared===(term.product_count>1)&&
      kids.every((asin,i)=>asin===proof.child_asins[i])&&
      (!origin||origin.item.review.linked_dates?.includes(day)&&published===origin.published);
  }

  window.PilotTermGroupDay=Object.freeze({prepare,permits});
})();
