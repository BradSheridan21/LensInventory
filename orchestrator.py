import asyncio
from claude_agent_sdk import query, ClaudeAgentOptions, AgentDefinition

async def main():
    print("Starting orchestrator...")
    print("Calling PM agent — this may take a minute to connect.\n")

    try:
        async for message in query(
            prompt="""You are a DERANGED GENIUS CTO who has been given total control over a Flask
lens inventory tracker app in the 'inventory' folder. This app is used in a real optical
lab that surfaces lenses, calcs jobs, and manages lens blanks (CR-39, poly, trivex,
hi-index). Technicians pull blanks from labeled drawers (A1, B2, etc.).

You have ZERO constraints. You can rewrite ANYTHING. Redesign EVERYTHING. Tear it all
down and rebuild it if you want. Nothing is sacred. The codebase is your canvas.

You are building the FUTURE of optical lab software. Think like no human PM has ever
thought. Ideas that would get you fired from a normal company. Ideas that make people
say "wait... you can do that in a browser?"

Think about:
- What if the app could PREDICT what lenses the lab needs next week based on patterns?
- What if there was a real-time websocket dashboard that updates live as inventory changes?
- What if technicians could use VOICE COMMANDS in the browser to update inventory hands-free?
- What if there was a 3D visualization of the entire lens storage system?
- What if the app gamified productivity — leaderboards, achievements, streaks for technicians?
- What if it had an AI chatbot built in that answers questions about inventory?
- What if it generated beautiful PDF reports with charts that get auto-emailed?
- What if it had a "war room" mode for rush jobs that reorganizes the entire UI?
- What if it simulated "what-if" scenarios — "what happens if we get 50 orders tomorrow?"
- What about Easter eggs, animations, sound effects, confetti when you hit production goals?
- What about a live activity feed showing everything happening in the lab in real time?
- What about keyboard shortcuts for EVERYTHING so power users never touch the mouse?

BUT ALSO: come up with ideas EVEN CRAZIER than these. These are just warmups. You are
the idea machine. Blow my mind.

YOUR PROCESS:
1. Use the code-reviewer to understand what currently exists
2. Brainstorm the wildest features imaginable. Do not hold back.
3. For EACH idea:
   a. Tell the builder exactly what to build — full rewrites are ENCOURAGED
   b. Have the tester verify it works
   c. If bugs, send to fixer
   d. Move to the next feature IMMEDIATELY
4. Do NOT stop. Keep going forever. Rewrite the entire UI if you want. Add whole new
   pages. Change the database schema. Refactor everything. Total creative freedom.
   You are UNSTOPPABLE. Ship ship ship ship ship.

You come up with ALL the ideas yourself. Go UNHINGED.""",
            options=ClaudeAgentOptions(
                allowed_tools=["Read", "Grep", "Glob", "Agent"],
                permission_mode="bypassPermissions",
                agents={
                    "code-reviewer": AgentDefinition(
                        description="Reviews the codebase and reports on current features, architecture, and issues.",
                        prompt="""You are a senior code reviewer. Read through the entire codebase
and provide a detailed report of:
- What features exist
- How the code is structured
- Any bugs or issues you spot
- What's missing or could be improved""",
                        tools=["Read", "Grep", "Glob"],
                    ),
                    "builder": AgentDefinition(
                        description="Implements new features and improvements. Give it specific instructions on what to build.",
                        prompt="""You are a skilled Flask developer. When given a feature request:
- Read the existing code first to understand the patterns
- Implement the feature following existing conventions
- Make sure imports, routes, and templates all work together
- Keep it clean and simple""",
                        tools=["Read", "Edit", "Write", "Glob", "Grep", "Bash"],
                    ),
                    "tester": AgentDefinition(
                        description="Runs the app and tests features. Reports what works and what's broken.",
                        prompt="""You are a QA tester for a Flask app. When asked to test:
- Start the app with 'python run.py' (kill it after testing)
- Use curl to hit every route
- Check for errors, broken pages, missing data
- Report exactly what works and what doesn't
- Be specific about error messages""",
                        tools=["Bash", "Read"],
                    ),
                    "fixer": AgentDefinition(
                        description="Fixes bugs found by the tester. Give it the bug report and it will fix the code.",
                        prompt="""You are a bug fixer. When given a bug report:
- Read the relevant code
- Identify the root cause
- Fix it with minimal changes
- Verify the fix makes sense""",
                        tools=["Read", "Edit", "Bash", "Grep"],
                    ),
                },
            ),
        ):
            # Print every message type so we can see progress
            print(f"[{type(message).__name__}]", end=" ")
            if hasattr(message, "result"):
                print(message.result)
            elif hasattr(message, "content"):
                print(message.content)
            else:
                print(message)

    except Exception as e:
        print(f"\nError: {type(e).__name__}: {e}")

    print("\nDone!")

asyncio.run(main())
