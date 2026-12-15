-- Review and deploy to DEV first; replaces the existing service-role-only RPC.
-- No table or data migration required. Existing RPC signature is unchanged.
CREATE OR REPLACE FUNCTION public.publish_ftc_match_windows(p_season_year smallint, p_event_code text, p_youtube_video_id text, p_windows jsonb, p_dry_run boolean DEFAULT true, p_processing_job_id bigint DEFAULT NULL::bigint)
 RETURNS jsonb
 LANGUAGE plpgsql
 SET search_path TO ''
AS $function$
declare w jsonb; mid bigint; ids bigint[]; nearby bigint[]; roster integer[]; start_at integer; action text; reason text; results jsonb:='[]'; planned jsonb:='[]'; n integer:=0; match_action text; identity_ids bigint[]; planned_key text; prior jsonb; manual boolean; final_row boolean; parent_event text; lock_event text; target_event text; target_phase text; target_number integer; target_series integer; official_roster integer[]; 
begin
if p_dry_run is null or p_youtube_video_id is null or p_youtube_video_id !~ '^[A-Za-z0-9_-]{11}$' or jsonb_typeof(p_windows) is distinct from 'array' or jsonb_array_length(p_windows)>2000 then raise exception 'Invalid publication request'; end if;
if not exists(select 1 from public.ftc_events where season_year=p_season_year and event_code=p_event_code) then raise exception 'Unknown event'; end if;
if not exists(select 1 from public.ftc_event_videos where season_year=p_season_year and event_code=p_event_code and verified and recording_type='competition' and (coalesce(substring(youtube_url from '^https://(?:www[.]|m[.])?youtube[.]com/(?:live/|shorts/)([A-Za-z0-9_-]{11})(?:[?#]|/?$)'), substring(youtube_url from '^https://youtu[.]be/([A-Za-z0-9_-]{11})(?:[?#]|/?$)'), case when youtube_url ~ '^https://(?:www[.]|m[.])?youtube[.]com/watch[?]' then substring(split_part(youtube_url,'#',1) from '[?&]v=([A-Za-z0-9_-]{11})(?:&|$)') end) = p_youtube_video_id)) then raise exception 'Unverified event video'; end if;
if p_processing_job_id is not null and not exists(select 1 from public.ftc_video_processing_jobs where id=p_processing_job_id and season_year=p_season_year and event_code=p_event_code and youtube_video_id=p_youtube_video_id and status='completed') then raise exception 'Invalid completed job'; end if;
-- p_event_code always identifies the verified recording and optional job.
select e.parent_event_code into parent_event from public.ftc_events e
 where e.season_year=p_season_year and e.event_code=p_event_code;
-- Lock both actual event identities in deterministic order, across either stream.
for lock_event in select distinct c from unnest(array[p_event_code,parent_event]) c
 where c is not null order by c loop
 perform pg_advisory_xact_lock(hashtextextended(p_season_year::text||':'||lock_event,0));
end loop;
for w in select value from jsonb_array_elements(p_windows) loop
n:=n+1; mid:=null; match_action:='reuse'; action:='review'; reason:=null; start_at:=null;
begin
final_row := coalesce(w->>'match_phase'='finals',false);
target_event := p_event_code;
target_phase := w->>'match_phase';
target_number := null;
target_series := 0;
official_roster := null;
manual := coalesce(w->'manual_correction'->'confirmed_played' = 'true'::jsonb and nullif(btrim(w->'manual_correction'->>'reason'),'') is not null,false);
if coalesce(w->>'verification_status','') not in ('verified','ocr_validated') or w->>'window_classification' is distinct from 'played' then reason:='not_verified';
elsif coalesce(w->>'match_phase','') not in ('qualification','playoff','finals') then reason:='unknown_phase';
elsif not final_row and (w ? 'target_event_code' or w ? 'official_match_number' or w ? 'first_series') then reason:='unexpected_final_identity';
elsif final_row and (w->>'verification_status' is distinct from 'verified'
 or w->>'validation_method' is distinct from 'first_finals'
 or w->>'event_code' is distinct from p_event_code
 or w->>'season_year' is distinct from p_season_year::text
 or w->>'youtube_video_id' is distinct from p_youtube_video_id
 or w->'eligible_for_verification' is distinct from 'true'::jsonb
 or w->'countdown_progression' is distinct from 'true'::jsonb
 or coalesce((w->>'start_estimate_samples')::integer,0)<2
 or w->>'target_event_code' is distinct from coalesce(parent_event,p_event_code)
 or not exists(select 1 from public.ftc_events e where e.season_year=p_season_year and e.event_code=w->>'target_event_code')
 or coalesce((w->>'official_match_number')::integer,0)<=0
 or coalesce((w->>'first_series')::integer,0)<=0
 or ((w->>'first_series')::integer is distinct from (w->>'match_number')::integer
     and (w->>'official_match_number')::integer is distinct from (w->>'match_number')::integer)
 or jsonb_typeof(w->'official_teams') is distinct from 'array'
 ) then reason:='invalid_verified_finals_identity';
elsif w->'needs_review' is distinct from 'false'::jsonb or (not manual and w->'countdown_progression' is distinct from 'true'::jsonb) then reason:='insufficient_gameplay_evidence';
elsif (not manual and coalesce((w->>'start_estimate_samples')::integer,0)<2) or w->>'estimated_start_seconds' is null then reason:='insufficient_start_evidence';
else
start_at:=(w->>'estimated_start_seconds')::integer;
target_number := (w->>'match_number')::integer;
if final_row then
 target_event := w->>'target_event_code';
 target_phase := 'playoff';
 target_number := (w->>'official_match_number')::integer;
 target_series := (w->>'first_series')::integer;
 select array_agg(value::integer order by value::integer) into official_roster
 from jsonb_array_elements_text(w->'official_teams');
end if;
select array_agg(distinct value::integer order by value::integer) into roster from jsonb_array_elements_text(w->'team_numbers_seen');
if cardinality(roster) is distinct from 4 or jsonb_array_length(w->'team_numbers_seen')<>4 then reason:='incomplete_roster';
elsif final_row and roster is distinct from official_roster then reason:='official_finals_roster_mismatch';
elsif start_at<0 or coalesce(trunc((w->>'first_seen_seconds')::numeric)::integer,-1)<0 or coalesce(trunc((w->>'last_seen_seconds')::numeric)::integer,-1)<trunc((w->>'first_seen_seconds')::numeric)::integer or coalesce((w->>'frames_seen')::integer,0)<(w->>'start_estimate_samples')::integer or nullif(w->>'match_window_version','') is null then reason:='invalid_window_metadata';
else
if final_row then
 select array_agg(m.id) into ids from public.ftc_matches m
 where m.season_year=p_season_year and m.event_code=target_event
 and m.match_phase=target_phase and m.match_number=target_number and m.first_series=target_series
 and roster=(select array_agg(t.team_number order by t.team_number) from public.ftc_match_teams t where t.match_id=m.id);
 select array_agg(m.id) into identity_ids from public.ftc_matches m
 where m.season_year=p_season_year and m.event_code=target_event and m.match_phase=target_phase
 and ((m.match_number=target_number and m.first_series=target_series)
      or (m.match_number=(w->>'match_number')::integer and m.first_series=0));
 planned_key := target_event||':playoff:'||target_number||':'||target_series;
else
select array_agg(m.id) into ids from public.ftc_matches m where m.season_year=p_season_year and m.event_code=p_event_code and m.match_phase=w->>'match_phase' and (case when m.match_phase='playoff' and not exists(select 1 from public.ftc_matches f where f.season_year=p_season_year and f.event_code=p_event_code and f.match_phase='playoff' and (f.match_number<>1 or f.first_series=0)) then m.first_series=(w->>'match_number')::integer else m.match_number=(w->>'match_number')::integer end) and roster=(select array_agg(t.team_number order by t.team_number) from public.ftc_match_teams t where t.match_id=m.id);
planned_key := p_event_code||':'||(w->>'match_phase')||':'||(w->>'match_number')||':0';
select array_agg(m.id) into identity_ids from public.ftc_matches m where m.season_year=p_season_year and m.event_code=p_event_code and m.match_phase=w->>'match_phase' and (m.match_number=(w->>'match_number')::integer or (m.match_phase='playoff' and m.match_number=1 and m.first_series=(w->>'match_number')::integer));
end if;
select x into prior from jsonb_array_elements(planned) x where x->>'identity'=planned_key limit 1;
if cardinality(ids)=1 and (not final_row or cardinality(identity_ids)=1) then mid:=ids[1];
elsif coalesce(cardinality(identity_ids),0)>0 or coalesce(cardinality(ids),0)>1 then reason:='official_identity_or_roster_mismatch';
elsif exists(select 1 from unnest(roster) t where not exists(select 1 from public.ftc_teams where team_number=t)) then reason:='unknown_team';
elsif prior is not null and prior->'roster' <> to_jsonb(roster) then reason:='conflicting_batch_roster';
else
match_action:=case when prior is null then 'create' else 'reuse_planned' end;
if not p_dry_run then
insert into public.ftc_matches(season_year,event_code,match_phase,match_number,first_series,first_verified_at) values(p_season_year,target_event,target_phase,target_number,target_series,now()) returning id into mid;
insert into public.ftc_match_teams(match_id,team_number,alliance,station) select mid,t,null,null from unnest(roster) t;
end if;
end if;
if reason is null then
select array_agg(id) into nearby from public.ftc_match_videos where match_id=mid and youtube_video_id=p_youtube_video_id and abs(start_seconds::bigint-start_at)<=15;
if coalesce(cardinality(nearby),0)>1 then reason:='ambiguous_existing_occurrence';
elsif cardinality(nearby)=1 then
if coalesce(w->>'detection_method','batch') <> 'live' and exists(select 1 from public.ftc_match_videos where id=nearby[1] and detection_method='live' and not batch_validated and manual_correction is null) then
action:='update'; reason:='upgrade_live_occurrence';
if not p_dry_run then
update public.ftc_match_videos set start_seconds=start_at, first_seen_seconds=trunc((w->>'first_seen_seconds')::numeric)::integer,last_seen_seconds=trunc((w->>'last_seen_seconds')::numeric)::integer,start_estimate_samples=(w->>'start_estimate_samples')::integer,frames_seen=(w->>'frames_seen')::integer,ocr_version=w->>'ocr_version',match_window_version=w->>'match_window_version',processing_job_id=p_processing_job_id,batch_validated=true,manual_correction=case when manual then w->'manual_correction' else null end where id=nearby[1];
end if;
else action:='skip'; reason:='existing_occurrence'; end if;
elsif exists(select 1 from jsonb_array_elements(planned) x where (x->>'identity')=planned_key and abs((x->>'start_seconds')::bigint-start_at)<=15) then action:='skip';reason:='duplicate_in_batch';
else
action:='insert';reason:=case when manual then 'manual_confirmed' else w->>'verification_status' end;
if not p_dry_run then
insert into public.ftc_match_videos(match_id,youtube_video_id,start_seconds,first_seen_seconds,last_seen_seconds,start_estimate_samples,frames_seen,ocr_version,match_window_version,processing_job_id,manual_correction,detection_method,batch_validated) values(mid,p_youtube_video_id,start_at,trunc((w->>'first_seen_seconds')::numeric)::integer,trunc((w->>'last_seen_seconds')::numeric)::integer,(w->>'start_estimate_samples')::integer,(w->>'frames_seen')::integer,w->>'ocr_version',w->>'match_window_version',p_processing_job_id,case when manual then w->'manual_correction' else null end,case when w->>'detection_method'='live' then 'live' else 'batch' end,coalesce(w->>'detection_method','batch')<>'live');
end if;
planned:=planned||jsonb_build_array(jsonb_build_object('match_id',mid,'start_seconds',start_at,'identity',planned_key,'roster',to_jsonb(roster)));
end if; end if; end if; end if;
exception when invalid_text_representation or numeric_value_out_of_range or invalid_parameter_value or check_violation or not_null_violation then action:='review';reason:='invalid_window_metadata'; end;
results:=results||jsonb_build_array(jsonb_build_object('index',n,'match_id',mid,'match_action',match_action,'match_phase',w->>'match_phase','match_number',w->>'match_number','target_event_code',target_event,'official_match_number',target_number,'first_series',target_series,'start_seconds',start_at,'action',action,'reason',reason));
end loop;
if not p_dry_run and exists(select 1 from jsonb_array_elements(results) x where x->>'action'='review') then raise exception 'Publication rejected; transaction rolled back'; end if;
return jsonb_build_object('dry_run',p_dry_run,'results',results,'insert_count',(select count(*) from jsonb_array_elements(results) x where x->>'action'='insert'),'update_count',(select count(*) from jsonb_array_elements(results) x where x->>'action'='update'),'skip_count',(select count(*) from jsonb_array_elements(results) x where x->>'action'='skip'),'review_count',(select count(*) from jsonb_array_elements(results) x where x->>'action'='review'));
end; $function$;
REVOKE EXECUTE ON FUNCTION public.publish_ftc_match_windows(smallint,text,text,jsonb,boolean,bigint) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.publish_ftc_match_windows(smallint,text,text,jsonb,boolean,bigint) TO service_role;
