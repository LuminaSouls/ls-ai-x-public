# LS AI X — public edition

LS AI X is the AI assistant of the LuminaSouls ecosystem (https://luminasouls.xyz).

This repository is the public, sanitized edition of the project. It contains the core model-routing and provider modules, the web interface, and the Android wrapper. Operational tooling, deployment infrastructure, credential storage, licensing, and mail integrations from the private edition are intentionally not included.

## Configuration

Copy `.env.example` to `.env` and fill in your own values. Provider API keys are read from environment variables only; never commit real keys or tokens.

## Layout

- `agent/app/` — core Python modules (configuration, LLM providers, routing, memory)
- `agent/app/web/` — web interface
- `android/` — Android wrapper

Binary image assets are omitted from this edition.

## Support

support@luminasouls.xyz · https://luminasouls.xyz/support
