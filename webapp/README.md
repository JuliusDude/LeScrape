# LeScrape web interface

From the LeScrape repository, install V2's dependencies and Flask. Build the React client once and start the local server.

    python -m pip install -r webapp/requirements.txt
    npm --prefix webapp ci
    npm --prefix webapp run build
    python -m webapp.server

Open http://127.0.0.1:8765. Select the state, district, court complex, establishment (where applicable), case type, filing year, and status. Select Find matching cases, answer the portal challenge in the monitor, and choose a case limit. Keep the server running during capture. The interface uses one worker and a ceiling of one request per second.

Select **Browse…** under **Save location** to navigate local drives and folders, enter a full local directory path, or leave the field blank to use `V2/output`. LeScrape creates a new `web_*` subfolder for the database, source responses, PDFs and exports. The run monitor shows the resulting folder, and Saved cases can open it after export.

Expand **Case data to scrape** and leave **All case data** selected for a full capture, or clear it and check the sections you need. Basic case information is included with every selection. Orders and judgments download PDFs when available. The monitor, saved runs, and spreadsheet show the selection. Specialized captures include a scope report and only the applicable output tables.

# Case storage

The shared SQLite library is `V2/output/case_library.sqlite3`. After a capture finishes, select **Save to DB** in the capture monitor, Saved cases, or Spreadsheet to publish its complete cases there. You can return to a saved run and publish it later. A CNR identifies one current snapshot across runs. The run directory retains its own database, PDFs and exports for historical review. The shared database points to the PDFs in those directories.

A specialized snapshot is complete for its selected mode. It can be published for a new CNR or update a snapshot from the same mode. A comprehensive snapshot takes precedence over a specialized one. Runs from a different specialized mode remain available in their original directories.

Each case write includes the header, parties, hearings, orders, interim applications, acknowledgement and captured source responses in one transaction. A missing linked detail or a failed write leaves the previous complete snapshot available. Failed attempts are recorded in the run database’s `errors` table. Historical run databases can contain partial cases from earlier versions.

Open the shared database in a SQLite client and run the reports in `V2/case_queries.sql`. Both reports use SQL supported by SQLite and PostgreSQL. The storage implementation currently uses SQLite.
