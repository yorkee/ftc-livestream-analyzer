-- Run after finals_fixture.sql and sql/championship_finals_publication.sql.
do $$
declare f jsonb; g jsonb; h jsonb; q jsonb; report jsonb; status jsonb;
begin
 f := '{"season_year":2026,"event_code":"WOODIE","youtube_video_id":"abcdefghijk","verification_status":"verified","validation_method":"first_finals","target_event_code":"PARENT","official_match_number":1,"first_series":1,"match_phase":"finals","match_number":1,"window_classification":"played","eligible_for_verification":true,"needs_review":false,"countdown_progression":true,"start_estimate_samples":3,"estimated_start_seconds":100,"first_seen_seconds":90,"last_seen_seconds":260,"frames_seen":20,"match_window_version":"4","team_numbers_seen":[1,2,3,4],"official_teams":[1,2,3,4]}'::jsonb;
 g := f || '{"match_number":2,"official_match_number":2,"estimated_start_seconds":300,"first_seen_seconds":290,"last_seen_seconds":460}'::jsonb;
 h := g || '{"match_number":3,"official_match_number":3,"estimated_start_seconds":500,"first_seen_seconds":490,"last_seen_seconds":660}'::jsonb;
 q := (f - 'target_event_code' - 'official_match_number' - 'first_series' - 'validation_method') || '{"match_phase":"qualification","match_number":1,"estimated_start_seconds":10,"first_seen_seconds":5,"last_seen_seconds":30}'::jsonb;
 report := jsonb_build_array(q,f,g);
 status := public.publish_ftc_match_windows(2026::smallint,'WOODIE','abcdefghijk',report,true,124);
 assert (status->>'insert_count')::int=3, status::text;
 assert not exists(select 1 from public.ftc_matches), 'dry run wrote matches';
 status := public.publish_ftc_match_windows(2026::smallint,'WOODIE','abcdefghijk',report,false,124);
 assert (status->>'insert_count')::int=3, status::text;
 assert (select count(*) from public.ftc_matches where event_code='PARENT' and match_phase='playoff' and match_number in (1,2) and first_series=1)=2, 'incorrect parent series';
 assert (select count(*) from public.ftc_matches where event_code='WOODIE' and match_phase='qualification')=1, 'incorrect source qualification';
 status := public.publish_ftc_match_windows(2026::smallint,'WOODIE','abcdefghijk',report,false,124);
 assert (status->>'skip_count')::int=3, status::text;
 status := public.publish_ftc_match_windows(2026::smallint,'MARIE','zyxwvutsrqp',
   jsonb_build_array(f || '{"event_code":"MARIE","youtube_video_id":"zyxwvutsrqp"}'::jsonb),false,125);
 assert (status->>'insert_count')::int=1, status::text;
 assert (select count(*) from public.ftc_matches where event_code='PARENT')=2, 'duplicate official match';
 assert (select count(*) from public.ftc_match_videos v join public.ftc_matches m on v.match_id=m.id where m.event_code='PARENT' and m.match_number=1 and m.first_series=1)=2, 'other-stream recording missing';
 assert (select count(*) from public.ftc_match_videos where processing_job_id=125)=1, 'wrong job provenance';
 status := public.publish_ftc_match_windows(2026::smallint,'WOODIE','abcdefghijk',
   jsonb_build_array(f || '{"target_event_code":"OTHER"}'),true,124);
 assert (status->>'review_count')::int=1, status::text;
 status := public.publish_ftc_match_windows(2026::smallint,'WOODIE','abcdefghijk',
   jsonb_build_array(f || '{"verification_status":"ocr_validated"}'),true,124);
 assert (status->>'review_count')::int=1, status::text;
 status := public.publish_ftc_match_windows(2026::smallint,'WOODIE','abcdefghijk',
   jsonb_build_array(f || '{"official_teams":[1,2,3,5]}'),true,124);
 assert (status->>'review_count')::int=1, status::text;
 status := public.publish_ftc_match_windows(2026::smallint,'WOODIE','abcdefghijk',
   jsonb_build_array(q || '{"target_event_code":"PARENT"}'),true,124);
 assert (status->>'review_count')::int=1, status::text;
 begin
  perform public.publish_ftc_match_windows(2026::smallint,'WOODIE','abcdefghijk',
    jsonb_build_array(h,f || '{"target_event_code":"OTHER"}'),false,124);
  raise exception 'Expected rollback';
 exception when others then
  if sqlerrm <> 'Publication rejected; transaction rolled back' then raise; end if;
 end;
 assert not exists(select 1 from public.ftc_matches where event_code='PARENT' and match_number=3 and first_series=1), 'rollback failed';
 status := public.publish_ftc_match_windows(2026::smallint,'WOODIE','abcdefghijk',
   jsonb_build_array(h || '{"official_match_number":4,"first_series":4}'),true,124);
 assert (status->>'review_count')::int=1, status::text;
 status := public.publish_ftc_match_windows(2026::smallint,'MARIE','zyxwvutsrqp',
   jsonb_build_array(h || '{"event_code":"MARIE","youtube_video_id":"zyxwvutsrqp"}'),false,125);
 assert (status->>'insert_count')::int=1, status::text;
 assert (select count(*) from public.ftc_matches where event_code='PARENT' and match_phase='playoff' and match_number in (1,2,3) and first_series=1)=3, 'missing finals game';
 assert not has_function_privilege('anon','public.publish_ftc_match_windows(smallint,text,text,jsonb,boolean,bigint)','EXECUTE'), 'anon can call';
 assert has_function_privilege('service_role','public.publish_ftc_match_windows(smallint,text,text,jsonb,boolean,bigint)','EXECUTE'), 'service_role cannot call';
end $$;
