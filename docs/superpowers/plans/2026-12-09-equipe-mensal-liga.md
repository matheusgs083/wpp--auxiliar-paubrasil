# Equipe mensal persistente da Liga Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tornar a participação mensal da Liga persistente sem eliminar os candidatos dinâmicos.

**Architecture:** O armazenamento mensal ganha uma inicialização idempotente. O dashboard usa a equipe persistida como participante e incorpora a fonte dinâmica apenas como candidata quando o código não pertence à competência.

**Tech Stack:** Python, FastAPI, JSON persistido, pytest.

**Spec:** `docs/superpowers/specs/2026-12-09-equipe-mensal-liga-design.md`

## Global Constraints

- Não alterar `reports.colaboradores` nem as cargas Promax.
- Participantes já persistidos não podem ser removidos por leitura dinâmica.
- A lista dinâmica deve continuar visível como candidata.

## Review Focus

- Competência sem equipe salva deve inicializar uma única vez com a lista histórica.
- Nova pessoa dinâmica deve virar candidata, não participante automática.
- Reinicialização deve reler a equipe mensal sem depender do cache em memória.
- Status mensal existente deve continuar aplicado após a inicialização.

### Task 1: Persistência da equipe mensal

**Files:**
- Modify: `services/liga_entrega_status_service.py`
- Test: `tests/test_liga_entrega_status_service.py`

- [ ] Escrever teste que exige inicialização idempotente sem substituir uma equipe existente.
- [ ] Implementar a inicialização da equipe para uma competência.
- [ ] Executar o teste direcionado.

### Task 2: Composição híbrida do dashboard

**Files:**
- Modify: `services/liga_entrega_dashboard_service.py`
- Modify: `tests/test_liga_entrega_roster.py`

- [ ] Escrever teste em que a equipe persistida resiste a uma fonte dinâmica diferente e a pessoa dinâmica adicional é candidata.
- [ ] Usar a equipe persistida como fonte de ranking e a fonte dinâmica como candidata.
- [ ] Executar os testes da Liga.
