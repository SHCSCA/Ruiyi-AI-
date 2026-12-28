-- No ad writes. This role can store validated reports only in the test warehouse.
GRANT USAGE ON SCHEMA v6,lx_source TO ruiyi_api_collector;
GRANT SELECT ON lx_source.binding,v6.deployment_binding,v6.sys_release_proof,v6.focus_manifest,
  v6.sys_contract,v6.sys_release,v6.sys_release_day,v6.sys_reconciliation TO ruiyi_api_collector;
GRANT SELECT(store_id,sid,status,marketplace,country_code,currency_code,timezone,
  advertising_authorized,profile_ids,updated_at) ON v6.dim_stores TO ruiyi_api_collector;
GRANT SELECT,INSERT ON v6.sys_batch,v6.ods_response,v6.ods_record,v6.ad_field_census,
  v6.dwd_ad_product_daily,v6.dwd_ad_search_term_daily,v6.dwd_ad_placement_daily,
  v6.dwd_ad_operation_timeline,v6.sys_capture_checkpoint,v6.sys_capture_page,
  v6.sys_capture_request,v6.sys_capture_fence,v6.sys_capture_gate,v6.sys_product_inflight
  TO ruiyi_api_collector;
GRANT UPDATE(state,verified_at) ON v6.sys_batch TO ruiyi_api_collector;
GRANT UPDATE(status,attempt,lease_id,lease_until,worker_sha256,run_id,page_no,next_offset,
  expected_rows,updated_at,completed_at,last_batch,last_error,not_before)
  ON v6.sys_capture_checkpoint TO ruiyi_api_collector;
GRANT UPDATE(task_key,slot) ON v6.sys_capture_fence TO ruiyi_api_collector;
GRANT UPDATE(paused,not_before,reason) ON v6.sys_capture_gate TO ruiyi_api_collector;
-- Only staging pages. _cleanup first proves the matching archived digest.
GRANT DELETE ON v6.sys_product_inflight TO ruiyi_api_collector;
GRANT EXECUTE ON FUNCTION v6.ensure_month(text,date) TO ruiyi_api_collector;
