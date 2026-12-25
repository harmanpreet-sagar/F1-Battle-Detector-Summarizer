"""
Replaying a cached historical race through the live pipeline.

`manifest` and `store` own the on-disk cache written by `python -m app.ingest`;
`timeline` merges one race's endpoints into a time-ordered stream of `events`,
with `track_status` reading race control's messages; `engine` steps that stream
on the live poll grid; `broadcast` turns a playlist of races into one schedule
that is a pure function of the wall clock.
"""
