# DealChain Agent — Stack Decisions

**Companion to `01-business-brief.md`, `02-architecture.md`, and `policy-rules.md` · v1 testnet prototype · Status: design proposal**

Recorded implementation choices for the synthetic-data prototype. These choices optimise for rapid, verifiable demonstration and are **not a claim of production readiness**.

| Area | Choice | Reason |
| --- | --- | --- |
| Smart contracts | Solidity with Hardhat 3 | Standard tooling, Node 22 already installed |
| Contract libraries | OpenZeppelin Contracts | Audited access control and ERC standards |
| Test network | Sepolia | Free, public, verifiable on Etherscan |
| Agent and API | Python 3.11+, FastAPI, Pydantic | Fast to build, typed outputs |
| Chain access from Python | web3.py | Writes decision hashes and reads state |
| Dashboard | Streamlit | Quick executive-style UI |
| Data | SQLite and synthetic CSV files | No server to run |
| LLM access | Provider-agnostic wrapper | Lets you swap Big Pickle, another API or a local model |

*Consistent with `02-architecture.md`: Sepolia carries hashes and settlement state only (no PII or confidential terms), and the LLM wrapper feeds an advisory agent behind the deterministic Policy Engine.*
