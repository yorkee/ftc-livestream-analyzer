create function public.publish_ftc_single_clip(p_season_year smallint,p_event_code text,p_match_phase text,p_youtube_video_id text,p_start_seconds integer,p_official_match jsonb,p_dry_run boolean default true)
returns jsonb language plpgsql security invoker set search_path='' as $$
declare mid bigint; vid bigint; n integer; s integer; roster integer[]; ids bigint[]; existing bigint[]; teams jsonb; result jsonb;
begin
if p_dry_run is null or p_season_year is null or p_event_code is null or p_match_phase is null or p_match_phase not in ('qualification','playoff') or p_youtube_video_id is null or p_youtube_video_id !~ '^[A-Za-z0-9_-]{11}$' or p_start_seconds is null or p_start_seconds<0 then raise exception 'Invalid clip request'; end if;
n := (p_official_match->>'match_number')::integer;
s := (p_official_match->>'first_series')::integer;
teams := p_official_match->'teams';
if n is null or n<1 or s is null or s<0 or jsonb_typeof(teams) is distinct from 'object' or not (teams ?& array['red1','red2','blue1','blue2']) or (select count(*) from jsonb_each(teams))<>4 or (p_official_match->>'score_red')::integer is null or (p_official_match->>'score_blue')::integer is null then raise exception 'Incomplete official match'; end if;
select array_agg(distinct value::integer order by value::integer) into roster from jsonb_each_text(teams);
if cardinality(roster)<>4 or array_position(roster,null) is not null or roster[1]<=0 then raise exception 'Invalid official roster'; end if;
perform pg_advisory_xact_lock(hashtextextended(p_season_year::text||':'||p_event_code,0));
if not exists(select 1 from public.ftc_events where season_year=p_season_year and event_code=p_event_code) then raise exception 'Unknown event'; end if;
if exists(select 1 from unnest(roster) t where not exists(select 1 from public.ftc_teams where team_number=t)) then raise exception 'Unknown team'; end if;
select array_agg(m.id) into ids from public.ftc_matches m where m.season_year=p_season_year and m.event_code=p_event_code and m.match_phase=p_match_phase and ((m.match_number=n and m.first_series=s) or (m.match_number=n and m.first_series=0) or (p_match_phase='playoff' and n=1 and s>0 and m.match_number=s and m.first_series=0));
select array_agg(m.id) into existing from public.ftc_matches m where m.id=any(ids) and roster=(select array_agg(t.team_number order by t.team_number) from public.ftc_match_teams t where t.match_id=m.id) and not exists(select 1 from public.ftc_match_teams t where t.match_id=m.id and t.alliance is not null and t.station is not null and (teams->>(t.alliance||t.station::text))::integer is distinct from t.team_number);
if coalesce(cardinality(ids),0)>0 and cardinality(existing) is distinct from 1 then raise exception 'Official identity or roster conflict'; end if;
mid:=existing[1];
select min(v.id) into vid from public.ftc_match_videos v where v.match_id=mid and v.youtube_video_id=p_youtube_video_id and abs(v.start_seconds::bigint-p_start_seconds)<=15;
if vid is not null then return jsonb_build_object('action','skip','reason','existing_occurrence','match_id',mid,'video_id',vid,'dry_run',p_dry_run); end if;
if exists(select 1 from public.ftc_match_videos v where v.youtube_video_id=p_youtube_video_id and abs(v.start_seconds::bigint-p_start_seconds)<=15 and v.match_id is distinct from mid) then raise exception 'Clip already associated with another match'; end if;
result:=jsonb_build_object('action','insert','match_action',case when mid is null then 'create' else 'reuse' end,'dry_run',p_dry_run);
if not p_dry_run then
if mid is null then
insert into public.ftc_matches(season_year,event_code,match_phase,match_number,first_series,first_verified_at) values(p_season_year,p_event_code,p_match_phase,n,s,now()) returning id into mid;
insert into public.ftc_match_teams(match_id,team_number,alliance,station) select mid,value::integer,left(key,-1),right(key,1)::integer from jsonb_each_text(teams);
end if;
insert into public.ftc_match_videos(match_id,youtube_video_id,start_seconds,first_seen_seconds,last_seen_seconds,start_estimate_samples,frames_seen,match_window_version,manual_correction) values(mid,p_youtube_video_id,p_start_seconds,p_start_seconds,p_start_seconds,0,0,'single_clip_v1',jsonb_build_object('confirmed_played',true,'reason','Manual single clip association with FIRST completed result','source','single_clip','official_match',p_official_match)) returning id into vid;
end if;
return result||jsonb_build_object('match_id',mid,'video_id',vid);
end; $$;
revoke all on function public.publish_ftc_single_clip(smallint,text,text,text,integer,jsonb,boolean) from public,anon,authenticated;
grant execute on function public.publish_ftc_single_clip(smallint,text,text,text,integer,jsonb,boolean) to service_role;