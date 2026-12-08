# Getting started with Fangorn

Fangorn lets you analyze data, maps, and documents by asking questions in plain
language. You describe what you want to find; an AI assistant works out which data
sources and analysis tools to use, runs them, and shows you the results on a map, in
tables, and in reports. Anything that works once can be saved and re-run on a
schedule, and can alert you when something changes.

This guide takes about 15 minutes. It covers signing in, your first analysis, reading
the results, and turning an analysis into a recurring watch.

> **Every deployment is different.** The data sources, analysis tools, and AI model
> available to you are chosen by the people who run your deployment. Where this
> guide says "your data sources", check the **Data Sources** panel to see what you
> actually have.

---

## 1. Before you start: how your data is handled

Read this first if you're deciding what to bring to the platform.

- **Workspaces are the boundary.** Everything you create (datasets, chats, saved
  scripts, alerts, uploaded documents) belongs to one workspace. People who aren't
  members of that workspace can't see it.
- **Every action is recorded.** Each tool the assistant runs is logged with who ran
  it, in which workspace, and what it produced. Any dataset can be traced back to
  the steps that made it (see **Lineage** in section 5).
- **Some data sources sit outside the platform.** When the assistant queries a
  connected external service, such as a public map server or a catalogue of
  imagery, the parameters of that query (for example, an area of interest) are sent
  to that service. The **Data Sources** panel lists what's connected.
- **The classification banner** across the top of the screen shows the marking your
  operators set for this deployment. Follow your organization's handling rules for
  what you upload and ask about.

If you need to know which AI model is used or where it runs, ask your deployment's
operators.

## 2. Sign in and pick a workspace

1. Open the platform address your operators gave you and sign in with your
   organization's account.
2. You land on **Workspaces**. You already have a **personal** workspace. It's
   private to you and can't be deleted, so it's a good place to experiment.
3. To work with others, choose **Create workspace**, give it a name, and choose
   **Team**. You become its owner.
4. Click a workspace card to open it.

![The Workspaces page, showing a personal workspace and the Create workspace button](images/01-workspaces.png)

![The Create workspace dialog](images/02-create-workspace.png)

You may also see **public** workspaces. These hold shared reference data that every
user can read but only their members can change.

### Sharing a workspace

Owners can share a workspace with **Share** on its card, or with the members icon in
the header. Choose **Add**, find a colleague by email, and pick a role:

| Role | Can see everything | Can run analyses and create things | Can manage members |
|---|---|---|---|
| **Viewer** | Yes | No | No |
| **Member** | Yes | Yes | No |
| **Owner** | Yes | Yes | Yes |

## 3. Find your way around

A new workspace opens with a single **Chat** panel. The screen is made of panels you
can split, resize, and switch:

- **Change what a panel shows:** click its title and pick another panel.
- **Split a panel:** hover over it and use the split icons.
- **Use a ready-made layout:** open **Layout** in the header.
  - **Analysis:** map, chat, and data explorer side by side. Start here.
  - **Briefing:** map, explorer, and chat, for presenting results.
  - **Builder:** saved scripts, map, and properties, for automating work.
- **Pop the chat out** into a floating window with **Ctrl+\\** (**Cmd+\\** on a Mac).

![The Layout menu open in the header, listing Analysis, Briefing, and Builder](images/03-layout-menu.png)

The panels you'll use most:

| Panel | What it's for |
|---|---|
| **Chat** | Ask questions and give instructions. |
| **Map** | See spatial results. Datasets can be shown or hidden here. |
| **Explorer** | Browse every dataset in the workspace: rows, schema, metadata, lineage, export. |
| **Timeline** | See time-based data over time. |
| **Artifacts** | Reports and documents the assistant has written for you. |
| **Document Upload** | Add your own PDFs and images. |
| **Data Sources** | See which data sources and tools are connected. |
| **Plans** | Saved scripts: re-run them or put them on a schedule. |
| **Alerts** | The status of everything your scripts are watching. |
| **Capabilities** | Models trained in this workspace, with a playground to try them. |

## 4. Run your first analysis

Switch to the **Analysis** layout, then type into the chat box. Press **Enter** to
send, or **Shift+Enter** for a new line.

Start broad, then narrow. For example:

1. *"What data sources do I have access to, and what do they provide?"*
2. *"Find earthquakes of magnitude 4.5 or greater in the last 7 days and show them
   on the map."*
3. *"Which region had the most? Make a table of the 10 strongest."*
4. *"Write a one-page summary of what you found."*

![The Analysis layout after asking for recent earthquakes: points on the map, the answer in chat, and the dataset's rows in Explorer](images/04-first-analysis.png)

Tips for good results:

- **Be specific about where and when.** Give coordinates as longitude then latitude,
  or a bounding box as min-longitude, min-latitude, max-longitude, max-latitude. A
  named place works too, but coordinates remove ambiguity.
- **Say what "interesting" means.** "Magnitude 4.5 or greater within 50 km of a
  coast" gets a better answer than "significant earthquakes".
- **Follow up in the same chat.** The assistant remembers the conversation, so "now
  only the ones deeper than 70 km" or "compare that with last month" works.
- **You can keep typing while it works.** Messages you send during an answer are
  queued; you can edit or cancel them before they're sent. Press **Esc** or **Stop
  generating** to interrupt.

### Bringing your own documents

Open **Document Upload** and drag in files: PDF, JPEG, PNG, or TIFF, up to 50 MB
each. Once uploaded, you can ask about them in chat, for example *"Summarize the
reports I uploaded and pull out every location mentioned."*

Other data comes from your connected data sources. If something you need isn't
there, ask your operators about connecting it.

![The Document Upload panel](images/07-document-upload.png)

## 5. Read the results and check the work

The assistant shows its working. Under each answer, **What ran** lists every tool it
called. Expand it to see each tool's name, what it was asked for (for example the
magnitude filter), what came back, how long it took, and whether it succeeded.
Where the assistant wrote code, choose **Show code** to see exactly what it ran.

![What ran expanded under an answer, listing the earthquake query and a SQL query with their inputs and timings](images/05-step-details.png)

Results land in your workspace as datasets:

- **Map:** spatial results appear automatically. Chips above the chat box show which
  datasets are on the map.
- **Explorer:** pick a dataset to see its **Rows**, **Schema**, and **Metadata**.
  Use **Show on Map** or **Hide from Map**, and **Export** to download it.
- **Lineage:** the **Lineage** tab in Explorer shows how a dataset was produced:
  which sources and steps it came from. Use it to check a result before you rely
  on it.

![The Lineage tab, tracing a query result back through a SQL step to the earthquake source](images/06-lineage.png)

**Treat results as analysis to verify, not as final answers.** The assistant can
misread a question or choose an unsuitable method. **What ran**, the code, and lineage
are there so you can check its work.

## 6. Turn it into a recurring watch

When an analysis is worth repeating, ask the assistant to save it as a script. For
example:

*"Check every hour for new earthquakes of magnitude 6 or greater and alert me when
one appears."*

The assistant writes a script, saves it, and tells you when it's scheduled. From
then on:

- **Plans** lists your saved scripts. Open one to **Run now**, change its
  **Schedule** (from every few minutes to monthly, or a custom schedule), edit its
  default parameters, or see its run history. Scheduled scripts run without the AI
  assistant, so repeat runs are fast and give consistent results.

![The Plans panel listing a scheduled script that runs every hour](images/08-plans.png)

![A saved script's page, with Run now, its recent runs, and its hourly schedule](images/09-script-detail.png)

- **Alerts** shows every watch your scripts report on, as **Alarm**, **OK**, or
  **Unknown**, with the reason and supporting evidence.

![The Alerts panel showing one watch in the OK state](images/10-alerts.png)
- **Notifications:** the bell in the header lights up when an alert changes. Click a
  notification to jump straight to that alert.

Alerts are set by the script itself, so to change what triggers one, ask the
assistant to change the script. You can't edit an alert in the Alerts panel.

## 7. Going further: train your own model

The assistant can build a predictive model from your data and publish it as a new
tool in your workspace. Describe the goal, for example *"Train a model that predicts
wildfire size from weather conditions, and deploy it."* The **Capabilities** panel
then shows the model's progress through each stage (Discover, Code, Train, Deploy,
Register), its health, and a **Playground** where you can try it. Once it's
deployed, the assistant and your scripts can use it like any other tool. It's only
visible inside the workspace that built it.

## 8. When something goes wrong

| What you see | What to try |
|---|---|
| The assistant says it has no data for your area or time | Check **Data Sources**. Coverage depends on what's connected. Try a wider area or time range. |
| **What ran** shows failed tools | The assistant usually retries or tries another approach. If it gives up, ask it what failed, or rephrase with more detail. |
| Results look wrong | Check **What ran**, **Show code**, and **Lineage**, then tell the assistant what's wrong in the same chat. |
| An answer seems based on old results | Each workspace keeps the datasets it has made, and the assistant may reuse them. Say "start fresh" or use a new workspace. |
| A panel says it is "not configured" or "not available" | That feature isn't enabled in your deployment. Ask your operators. |
| You can't add members or change settings | Only workspace owners can. Ask an owner. |

For anything else, contact your deployment's operators.
