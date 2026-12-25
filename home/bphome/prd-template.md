# Product requirements document

> Replace each text in square brackets, and delete the lines that you do not need. Keep the
> headings: the Conductor looks for every one of them. When a section does not apply, write why
> in one sentence.

## Document Control

- Document: [Name of the product or feature]
- Author: [Name]
- Owner: [Who decides about this product]

## 1. Executive Summary

### 1.1 Purpose

[What this document covers, in two or three sentences]

### 1.2 Project Overview

[What will be built, and for whom]

### 1.3 Business Case Summary

[Why it is worth building now]

## 2. Business Context

### 2.1 Business Problem Statement

[The problem, who has it, and what it costs them today]

### 2.2 Business Objectives

- BO-001: [Objective, how it is measured, and the target]

### 2.3 Strategic Alignment

[Which larger goal this supports]

### 2.4 Stakeholders

- [Role or name]: [what they need from this, and what they decide]

## 3. Scope

### 3.1 In Scope

- IS-001: [Feature or capability] ([must have, should have or could have])

### 3.2 Out of Scope

- [What will not be built, and why]

### 3.3 Assumptions

- A-001: [What you take for granted, and what happens if it is wrong]

### 3.4 Constraints

- [Limit on budget, time, technology, rules or people]

### 3.5 Dependencies

- D-001: [What this waits for, who owns it, and what a delay would do]

### 3.6 Intent Engineering

> This section tells the agents what to do when two goals pull in different directions. They
> cannot find that out by themselves.

#### 3.6.1 Objectives (Ranked by Priority)

1. [What matters most, and how you will see that it was reached]
2. [What comes second]
3. [What comes third]

#### 3.6.2 Trade-Off Rules

- Speed or safety: [which one wins, and when]
- Completeness or an early release: [which one wins, and when]
- Cost or quality: [which one wins, and when]

#### 3.6.3 Delegation Boundaries

- Agents decide alone: [for example tests, documentation, refactoring inside one module]
- Agents ask first: [for example new dependencies, changes to a public interface]
- Only a person does it: [for example a release to production, a payment]

#### 3.6.4 Hard Limits (Inviolable)

- [What must never happen, whatever the pressure]

## 4. Requirements

### 4.1 Business Requirements

- BR-001: [Requirement]. Accepted when: [how to check it]

### 4.2 Functional Requirements

#### 4.2.1 [First feature]

- FR-001: As a [user], I want [action] so that [benefit].
  Accepted when: given [state], when [action], then [result].

### 4.3 Non-Functional Requirements

#### 4.3.1 Performance Requirements

- NFR-P001: [Measure, target and how it is measured]

#### 4.3.2 Security Requirements

- NFR-S001: [Sign-in, permissions, data protection, what is logged]

#### 4.3.3 Scalability Requirements

- NFR-SC001: [Users and data at the start, and the growth to plan for]

#### 4.3.4 Usability Requirements

- NFR-U001: [Accessibility level, screen sizes, browsers]

#### 4.3.5 Reliability Requirements

- NFR-R001: [Longest outage and largest data loss that are acceptable]

#### 4.3.6 Compliance Requirements

- NFR-C001: [Law, standard or contract that applies, and the evidence it needs]

## 5. Product Specifications

### 5.1 User Personas

- [Name or role]: [what they want, what stops them today, how skilled they are]

### 5.2 User Journeys

1. [The user starts here]
2. [Then does this, and the product answers so]
3. [The user has what they came for]

### 5.3 Feature Specifications

[For each feature: what it does, its rules, its limits, and what it says when something fails]

### 5.4 Data Requirements

#### 5.4.1 Data Entities

- [Thing that is stored]: [where it comes from, and how long it is kept]

#### 5.4.2 Data Model (High-Level)

[How the things that are stored relate to each other]

#### 5.4.3 Data Migration

[Existing data to bring over, or why there is none]

### 5.5 Integration Requirements

- [Other system]: [what is exchanged, how often, and what happens when it is away]

### 5.6 UI/UX Requirements

#### 5.6.1 Design Principles

- [What the screens should always do]

#### 5.6.2 Wireframes/Mockups

[Links to the screens, or a description of each one]

#### 5.6.3 Component Specifications

- [Part of a screen]: [its states, and how it works with a keyboard]

## 6. Technical Approach

### 6.1 Architecture Overview

[The main parts and how they talk to each other]

### 6.2 Technology Stack

- [Layer]: [technology, and why]

### 6.3 API Specifications

- [Method and path]: [purpose, who may call it, what goes in and comes out]

### 6.4 Security Architecture

[Where the trust boundaries are, and what protects each one]

## 7. Testing Strategy

### 7.1 Test Levels

- [Unit, integration, end to end, performance, security]: [what each must cover]

### 7.2 Acceptance Criteria Matrix

| Requirement | Test | Passes when |
|-------------|------|-------------|
| [FR-001] | [Test] | [Result] |

### 7.3 UAT Plan

[Who tries it before release, and what they try]

## 8. Implementation Plan

### 8.1 Phases

1. [First phase]: [what works at its end]

### 8.2 Milestones

- [Milestone]: [date, and how you know that it was reached]

### 8.3 Resource Requirements

[People, services and budget]

## 9. Risk Management

### 9.1 Risk Register

- R-001: [What can go wrong, how likely it is, and what it would cost]. Answer: [what you do]

### 9.2 Risk Matrix

[Which of the risks above you act on first]

## 10. Success Metrics

### 10.1 Key Performance Indicators (KPIs)

- [Measure]: [value today, and the target]

### 10.2 Success Criteria

[What must be true to call this a success]

### 10.3 Post-Launch Evaluation

[What you look at after the release, and when]

## 11. Appendices

[Glossary, sources and related documents, or why there are none]

## 12. Approvals

The approval is recorded in the dashboard, with its date and the SHA-256 of the approved text.
