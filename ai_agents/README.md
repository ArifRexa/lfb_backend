# AI Agents Module (`ai_agents`)

## Module Purpose

`ai_agents` is the backend AI automation layer. It provides:

- multi-agent orchestration for business-assistant conversations,
- tool execution with human-in-the-loop (HITL) approvals,
- workflow draft/resume support,
- project creation from conversation context,
- badge/rule automation for operational data quality and escalation.

It exposes both REST endpoints and WebSocket assistants.

## What This Module Owns

- AI session and message persistence:
  - `ChatSession`, `ChatMessage`, `ChatSessionEvent`,
  - `BusinessSession`, `BusinessMessage`, `BusinessOperation`.
- Workflow persistence/auditing:
  - `WorkflowDraft`, `BravoAuditEvent`, `UserContext`.
- Badge system:
  - `Badge` (GenericForeignKey to cross-app objects), `BadgeType`, resolution/escalation methods.
- Runtime orchestration and routing:
  - `AgentOrchestrator` and orchestrator submodules in `orchestrator/`.
- WebSocket consumers:
  - `BusinessAssistantConsumer`,
  - `ProfessionalChatbotConsumer`.
- AI services:
  - project creation service,
  - badge rules engine,
  - invoice extraction/general extraction services.
- Celery tasks for Slack/task automation, workflow cleanup, badge digest/escalation checks.

## Main Data Flow

- **Business assistant (primary path)**
  - Client connects to `ws/ai/assistant/` or `ws/ai/assistant/{session_id}/`.
  - `BusinessAssistantConsumer` initializes `BusinessSessionManager` + `AgentOrchestrator`.
  - User messages call `AgentOrchestrator.process_message()`.
  - Orchestrator routes across agents/tools, persists operations, and sends callbacks for status/response/approval events.
  - Write-intent tool actions are surfaced as approval requests and resumed via `process_approval()`.
- **Project-creation chatbot (legacy/parallel path)**
  - `ProfessionalChatbotConsumer` streams model output.
  - On completion signal, project creation is delegated to `ProjectCreationService.create_from_conversation()`.
- **Project creation service**
  - formats conversation -> structured extraction (`ComprehensiveProjectExtraction`) -> HTML brief generation -> project + merch persistence.
- **Badge lifecycle**
  - `BadgeRulesEngine.evaluate_object()` creates/resolves badges by rules for object types (`project`, `task`, `order`, `bill`, `product`).
  - Escalation and digest delivery are scheduled via Celery.

## API Endpoints And What Each Endpoint Does

Base routes in `ai_agents/urls.py`:

- `chat-sessions` (`ChatSessionViewSet`)
  - `GET /chat-sessions/`: list sessions (role-filtered).
  - `GET /chat-sessions/{id}/`: detailed session.
  - `GET /chat-sessions/{id}/messages/`: session messages ordered by sequence.
  - `GET /chat-sessions/statistics/`: aggregate counts/rates.
- `business-sessions` (`BusinessSessionViewSet`)
  - CRUD with role-based scope.
  - `DELETE` is soft-delete (`is_deleted=True`, status `abandoned`).
  - `GET /business-sessions/{id}/messages/`: messages for session.
  - `GET /business-sessions/deleted/`: soft-deleted sessions.
  - `POST /business-sessions/{id}/restore/`: undelete and reactivate.
  - `DELETE /business-sessions/{id}/permanent-delete/`: hard delete (admin-only).
- `badges` (`BadgeViewSet`)
  - `GET /badges/`, `GET /badges/{id}/`.
  - `GET /badges/count/`: unresolved badge counts by type for current user.
  - `POST /badges/{id}/resolve/`: manual resolution.
  - `POST /badges/{id}/escalate/`: escalate to another user.
  - `GET /badges/digest/`: grouped digest payload.
  - `GET /badges/for-object/?content_type=&object_id=&app_label=`: object-scoped badges.
- **Fireflies Context Injection** (staff-only; `views_fireflies_context.py`)
  - `GET /fireflies-context/suggestions/`: proactive meeting nudge for a Scout object.
  - `POST /fireflies-context/attach-link/`: attach meeting (`meeting_db_id`, `fireflies_id`, or `meeting_url`; `from_proactive`, `auto_extract`).
  - `POST /fireflies-context/dismiss/`: dismiss suggestion per user.
  - `POST /fireflies-context/upload-markdown/`: multipart `.md` upload.
  - `GET /fireflies-context/injections/`: Context hub list.
  - `GET /fireflies-context/injections/{id}/`: review detail (grouped items).
  - `POST /fireflies-context/injections/{id}/extract/`: queue extraction pipeline.
  - `PATCH /fireflies-context/injections/{id}/scope/`: markdown scope metadata.
  - `POST /fireflies-context/injections/{id}/rematch/`: re-run matching.
  - `POST /fireflies-context/injections/{id}/apply/`: confirm + execute.
  - `PATCH /fireflies-context/injections/{id}/retain/`: set/clear Context Library retention.
  - `GET /fireflies-context/library/`: list retained context entries.
  - `GET /fireflies-context/library/search/?q=`: search retained context.
  - Docs: `docs/august/README-fireflies-context.md`

WebSocket routes in `ai_agents/routing.py`:

- `ws/ai/chatbot/{session_id}/` -> `ProfessionalChatbotConsumer`.
- `ws/ai/assistant/` and `ws/ai/assistant/{session_id}/` -> `BusinessAssistantConsumer`.

## Important Models And Relationships

- `ChatSession` links to `user.User` and optional `project.Project`.
- `BusinessSession` links to `user.User`; stores title/current agent/soft-delete flag/metadata.
- `BusinessOperation` tracks tool calls, approvals, handoffs, success/error, and duration.
- `WorkflowDraft` links to `BusinessSession` and stores workflow state + pending writes + lock references + expiration.
- `UserContext` is a one-to-one per-user persistent key/value context store.
- `Badge` uses `content_type` + `object_id` (`GenericForeignKey`) to attach to objects across apps (project/task/order/bill/product).
- `Badge` ownership/escalation links to `user.User` (`owner`, `escalated_to`).

## Background Jobs / Async Processing

Celery tasks in `ai_agents/tasks.py`:

- `ai_agents.run_slack_project_task_agent`
  - fetches Slack channel messages for active linked projects and uses AI to create/update tasks.
- `ai_agents.generate_product_order_from_project`
  - derives product/order actions from a project and chat context.
- `ai_agents.test_agent`
  - setup/diagnostic check task.
- `ai_agents.cleanup_abandoned_workflow_drafts`
  - marks expired drafts abandoned and releases workflow locks.
- `ai_agents.generate_daily_badge_digests`
  - creates daily badge digest notifications.
- `ai_agents.check_badge_escalations`
  - escalates unresolved blocking badges older than threshold.

Signals in `ai_agents/signals.py` define post-save badge evaluation hooks for:

- `project.Project`, `project.Task`, `purchase_order.Order`, `billing.Bill`, `client.Order`, `inventory.Product`.

Management commands:

- none implemented (only `management/commands/__init__.py`).

## External Integrations And Dependencies

- LLM providers:
  - OpenAI (`ChatOpenAI`/`openai` SDK usage across agents/services/tools),
  - Anthropic support via provider switch in base agent factory.
- Cross-app integrations:
  - `integration` (Slack, Gmail, Fireflies models/services),
  - `project`, `client`, `purchase_order`, `billing`, `inventory`,
  - `notification` for digest delivery.
- Realtime/async stack:
  - Django Channels + websocket consumers,
  - Celery (scheduled and async jobs).
- Pydantic schemas for extraction/plan/workflow payload contracts.

## Important Settings, Env Vars, Or Operational Assumptions

Observed config dependencies:

- `OPENAI_API_KEY` (required by most agent paths).
- Optional Anthropic path:
  - `LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY`.
- Feature flags affect orchestration behavior:
  - `USE_WORKFLOW_ENGINE`,
  - `BRAVO_NEW_ROUTER`,
  - `BRAVO_USE_PLANNER`,
  - `BRAVO_PARALLEL_TOOL_CALLS`,
  - `LLM_ENABLE_CACHE`.
- Cost/guardrail settings:
  - `BRAVO_COST_LIMITS`.
- Operational assumptions:
  - Channels ASGI wiring enabled,
  - Celery worker + beat running,
  - shared cache backend suitable for workflow lock semantics.

## Known Caveats, Edge Cases, And Design Notes

- Inferred from code: `AiAgentsConfig.ready()` does not import `ai_agents.signals`, so badge auto-evaluation receivers may not register unless imported elsewhere.
- There are two active assistant paradigms (`BusinessAssistantConsumer` and `ProfessionalChatbotConsumer`) with overlapping capabilities; behavior may diverge over time.
- `BusinessSession` delete is soft-delete by default in API, while `permanent-delete` hard-deletes (admin only); downstream tooling should handle both cases.
- Workflow lock safety depends on cache backend behavior; non-shared/local-memory cache in multi-worker setups can break lock guarantees (inferred from lock-based design).
- Some module docs/comments still mention Redis-specific session wording in paths now using DB session manager (inferred consistency drift).

## Daily Maintenance Note

This README should be reviewed and refreshed regularly. A nightly script updates package/app README files, but this file should still be validated against real code whenever orchestration logic, tool contracts, workflows, websocket behavior, or badge rules change.
