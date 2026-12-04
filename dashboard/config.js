/*
  Where is the cloud engine, if any?

  In plain words:
    When the engine itself serves this page (python run.py, or the cloud service),
    leave this empty: the page talks to the address it came from.
    When the page sits on a static website (Firebase Hosting), put the address of
    the cloud engine here, for example "/cte/api". The page tries it before it
    falls back to the recorded snapshot.
*/
window.CTE_CLOUD_API = "";
