-- DISPOSABLE empty DB only. Minimal production-shaped schema for RPC smoke tests.
do $$ begin
 if to_regclass('public.ftc_matches') is not null then
   raise exception 'Finals integration test requires an empty disposable database';
 end if;
end $$;
create role anon;
create role authenticated;
create role service_role;
create table public.ftc_events(season_year smallint,event_code text,parent_event_code text,primary key(season_year,event_code));
create table public.ftc_event_videos(season_year smallint,event_code text,youtube_url text,verified boolean,recording_type text);
create table public.ftc_video_processing_jobs(id bigint primary key,season_year smallint,event_code text,youtube_video_id text,status text);
create table public.ftc_teams(team_number integer primary key);
create table public.ftc_matches(id bigint generated always as identity primary key,season_year smallint,event_code text,match_phase text check(match_phase in ('qualification','playoff')),match_number int,first_series int,first_verified_at timestamptz,unique(season_year,event_code,match_phase,match_number,first_series));
create table public.ftc_match_teams(match_id bigint references public.ftc_matches(id),team_number integer,alliance text,station text,unique(match_id,team_number));
create table public.ftc_match_videos(id bigint generated always as identity primary key,match_id bigint references public.ftc_matches(id),youtube_video_id text,start_seconds int,first_seen_seconds int,last_seen_seconds int,start_estimate_samples int,frames_seen int,ocr_version text,match_window_version text,processing_job_id bigint references public.ftc_video_processing_jobs(id),manual_correction jsonb,detection_method text,batch_validated boolean,unique(match_id,youtube_video_id,start_seconds));
insert into public.ftc_events values(2026,'PARENT',null),(2026,'WOODIE','PARENT'),(2026,'MARIE','PARENT'),(2026,'OTHER',null);
insert into public.ftc_event_videos values(2026,'WOODIE','https://www.youtube.com/watch?v=abcdefghijk',true,'competition'),(2026,'MARIE','https://www.youtube.com/watch?v=zyxwvutsrqp',true,'competition');
insert into public.ftc_video_processing_jobs values(124,2026,'WOODIE','abcdefghijk','completed'),(125,2026,'MARIE','zyxwvutsrqp','completed');
insert into public.ftc_teams values(1),(2),(3),(4),(5);
