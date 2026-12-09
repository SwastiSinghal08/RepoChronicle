<img width="347" height="117" alt="image" src="https://github.com/user-attachments/assets/eddd541b-255e-4141-ab68-0f815fee2998" />

# RepoChronicle

### Understand any codebase. Instantly.

RepoChronicle is a codebase intelligence platform that converts GitHub repositories into interactive knowledge graphs, helping developers understand code structure, dependencies, ownership, and development history through an AI assistant.

## Live Demo


**[Open RepoChronicle]( https://repochronicle.onrender.com)**

You can sign up, connect a GitHub repository, generate its knowledge graph and explore the codebase using the AI assistant.

## Features

- **Repository Analysis:** Connect and analyse GitHub repositories.
- **Knowledge Graph:** Visualise files, functions, developers and their relationships.
- **File Ownership:** Identify contributors working on different files.
- **Commit History:** Explore repository changes and development activity.
- **Dependency Analysis:** Understand connections between functions and files.
- **Code Hotspots:** Identify files with significant development activity.
- **Co-changed Files:** Discover files that frequently change together.
- **AI Assistant:** Ask questions about your repository using connected analysis tools.

## How It Works

1. Connect a GitHub repository.
2. Analyse its code structure and Git history.
3. Generate a knowledge graph using Relate.
4. Explore repository relationships through the dashboard.
5. Ask the AI assistant questions about the codebase.


## How It Uses Relate

RepoChronicle uses Relate in Directory mode to represent files, functions, developers and commits as an interconnected knowledge graph. It enables graph-based exploration of dependencies, code ownership and development history.

## Architecture & Persistence

Python and FastAPI handle repository analysis and graph queries. Relate stores the knowledge graph, while Supabase PostgreSQL stores user, session and repository metadata. Graph archives are stored in Supabase Storage and restored when needed, allowing persistence across Render redeployments.

## AI Assistant

The AI assistant uses backend tools to query the Relate graph for file ownership, function dependencies, commit history, hotspots and co-changed files, providing repository-specific answers through natural-language questions.

## Tech Stack

| Component | Technology |
|---|---|
| Backend | Python, FastAPI |
| Frontend | HTML, CSS, JavaScript |
| Graph Database | Relate |
| AI Models | Ollama, API-based providers |
| Authentication | Supabase Auth, GitHub OAuth |
| Storage | Supabase Storage |
| Repository Integration | GitHub |

## Project Structure

```text
RepoChronicle/
├── static/              # Frontend
├── supabase/            # Supabase configuration
├── HTTP-SERVER-/        # Sample repository
├── build_graph.py       # Graph generation
├── tools.py             # Repository analysis tools
├── server.py            # FastAPI application
├── requirements.txt
├── Dockerfile
└── README.md


## Run Locally

### Prerequisites
- Python 3.10+
- Git
- Supabase project
- GitHub OAuth application

### 1. Clone the repository

```bash
git clone https://github.com/SwastiSinghal08/RepoChronicle.git
cd RepoChronicle
```

### 2. Install dependencies

```bash
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure environment variables

Create a `.env` file using `.env.example` and add your required Supabase and GitHub OAuth credentials.

Never commit your actual `.env` file or secret keys.

### 4. Start the application

```bash
python -m uvicorn server:app --host 127.0.0.1 --port 8000 --reload
```

Open **http://127.0.0.1:8000** in your browser.

## AI Assistant

RepoChronicle supports cloud AI providers through API keys and local models through Ollama. 
Workflow build in n8n to show how AI assistant performs repository analysis by tool calling.


<img width="557" height="256" alt="image" src="https://github.com/user-attachments/assets/eedc9d4c-b2bb-4c79-a055-0778a6fd2a36" />


## Challenges and Learnings

Building RepoChronicle involved working with graph databases, extracting meaningful relationships from Git history, integrating backend tools , handling AI tool calling and implementing authentication and persistent storage.

The project helped me explore how graph-based representations and AI agents can make unfamiliar codebases easier to understand.

## Future Improvements

- Advanced change-impact analysis.
- Improved dependency exploration.
- Code Debug in case of faulty code .
- Support for mulitple repository .

## License

Licensed under the Apache License 2.0. See [LICENSE](LICENSE).

---

**Built by Swasti Singhal**
