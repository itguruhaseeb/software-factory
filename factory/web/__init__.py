"""The Software Factory web app: request intake, plan approval, run monitor, harness report.

Start it with `factory serve`. It needs only the standard library, so it runs
anywhere the factory runs. The engine underneath is unchanged: the app calls the
planner, waits for a person to approve the plan, then runs the build line.
"""
