# pickem-data

Pulls odds (UK bookmakers), confirmed kick-off times, league tables and xG/xGA for
the Premier League, Championship, League One and League Two into `data/latest.md`,
every Thursday 18:00 UTC and Tuesday 06:00 UTC. The pick'em research task reads it.

## One-time setup (about 15 minutes)

1. Get a free key at https://the-odds-api.com (free plan; this uses about 8 requests a week).
2. On GitHub, create a new **public** repository called `pickem-data`.
   (Public so the research task can read the data file without a password.
   Your API key stays secret; it is never in the files.)
3. Upload everything in this folder to it, keeping the `.github/workflows` folder.
   Easiest: on the empty repo page choose "uploading an existing file" and drag the
   unzipped folder contents in. If the `.github` folder doesn't upload (hidden folder),
   use "Add file > Create new file", name it `.github/workflows/pickem-data.yml`
   and paste that file's contents.
4. Repo **Settings > Secrets and variables > Actions > New repository secret**:
   name `ODDS_API_KEY`, value = your key.
5. Repo **Settings > Actions > General > Workflow permissions**: choose
   "Read and write permissions", Save.
6. **Actions** tab > "Pick'em data" > **Run workflow**. After a minute or so,
   `data/latest.md` should appear. Open it and check the odds and the xG tables.
7. Tell Claude your GitHub username so the research tasks can find the file.

If a league's xG table comes out empty, FotMob didn't serve it; the research task
will ask you for a footystats screenshot of just that league.
