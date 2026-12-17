# LeScrape web interface

From the LeScrape repository, install V2's dependencies and Flask. Build the React client once and start the local server.

    python -m pip install -r webapp/requirements.txt
    npm --prefix webapp ci
    npm --prefix webapp run build
    python -m webapp.server

Open http://127.0.0.1:8765. Select the state, district, court complex, establishment (where applicable), case type, filing year, and status. Select Find matching cases, answer the portal challenge in the monitor, and choose a case limit. Keep the server running during capture. The interface uses one worker and a ceiling of one request per second.

To begin partway through the search results, enter a CNR or full case number in **Starting case** beside the case limit. The starting case counts toward the limit, and the run continues in the order returned by the portal. Leave the field blank to start at the first result.

Select **Browse…** under **Save location** to navigate local drives and folders, enter a full local directory path, or leave the field blank to use `V2/output`. LeScrape creates a new `web_*` subfolder for the database, source responses, PDFs and exports. The run monitor shows the resulting folder, and Saved cases can open it after export.

Expand **Case data to scrape** and leave **All case data** selected for a full capture, or clear it and check the sections you need. Basic case information is included with every selection. Orders and judgments download PDFs when available. The monitor, saved runs, and spreadsheet show the selection. Specialized captures include a scope report and only the applicable output tables.

# Case storage

The shared SQLite library is `V2/output/case_library.sqlite3`. After an **All case data** capture finishes, select **Save to DB** in the capture monitor, Saved cases, or Spreadsheet to publish its complete cases. You can return to an eligible run and publish it later. A CNR identifies one current snapshot across runs. The shared database points to the PDFs in each run directory.

Each run keeps its own database and exports. Runs with a custom selection remain available in Saved cases.

Each case write includes the header, parties, hearings, orders, interim applications, acknowledgement and captured source responses in one transaction. A missing linked detail or a failed write leaves the previous complete snapshot available. Failed attempts are recorded in the run database’s `errors` table. Historical run databases can contain partial cases from earlier versions.

Open the shared database in a SQLite client and run the reports in `V2/case_queries.sql`. Both reports use SQL supported by SQLite and PostgreSQL. The storage implementation currently uses SQLite.
