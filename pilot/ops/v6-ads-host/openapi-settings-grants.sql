-- Apply after v6_settings_reuse.sql, in the very same owner transaction.
GRANT SELECT (batch_id,page_no,row_no,raw_payload) ON v6.ods_record_resolved TO ruiyi_pc_app;
GRANT SELECT ON v6.ods_record_resolved TO ruiyi_api_collector;
GRANT SELECT,INSERT ON v6.ods_setting_reference TO ruiyi_api_collector;
