---
source_id: documentation_security_compliance_nda
document_title: Security, Compliance (GDPR, HIPAA) & NDA
content_type: documentation
url: https://dataforest.ai/
updated_at: 2026-12-29
language: en
service_category: general
---

# Security, Compliance (GDPR, HIPAA) & NDA

## NDA & Confidentiality Before Discovery

DATAFOREST states that it can sign a non-disclosure agreement (NDA) before the first technical call. A prospective client can request an NDA in the project inquiry or raise it when the team responds. The company also describes signing an NDA where needed as part of the initial engagement process. The exact NDA form, signatories, governing law, and execution sequence should be confirmed with the business contact.

Before an NDA and an agreed data-handling process are in place, share only the information needed to describe the business problem. Use synthetic, masked, or aggregated examples where possible. Do not send passwords, API keys, production credentials, unredacted personal records, payment data, protected health information (PHI), or confidential source code through a public website form or ordinary email.

For technical discovery, agree on approved transfer channels, authorized participants, least-privilege access, data location, retention and deletion expectations, and whether the team can use a client-controlled environment. Access should be limited to the project need and removed when no longer required. Specific controls must be recorded in the project security plan and contract.

## Regulatory Compliance (GDPR, HIPAA, SOC 2 Readiness)

DATAFOREST's website describes GDPR and HIPAA requirements as part of its delivery approach. Its data-engineering materials refer to PII handling, governance, access control, data lineage, and compliance requirements being considered during architecture and implementation. A healthcare data-warehouse case describes a Databricks Medallion Architecture that unified 21 sources while supporting HIPAA compliance. These statements describe delivery capabilities and project practices; they do not establish that DATAFOREST itself holds a particular regulatory certification or that every solution is automatically compliant.

For GDPR-related work, requirements should be mapped to the client's role and processing context. Relevant design topics can include data minimization, purpose limitation, access controls, retention and deletion, data-subject request workflows, processing records, regional hosting, and vendor/subprocessor review. The client remains responsible for determining its legal obligations and approving the processing arrangement.

For HIPAA-regulated work, the project must establish whether DATAFOREST or a hosting/provider party acts as a business associate and whether a Business Associate Agreement (BAA) is required. PHI access, permitted uses, safeguards, auditability, incident handling, and subcontractor responsibilities must be explicitly agreed. Do not claim that HIPAA compliance is achieved solely by using a particular cloud or AI provider.

Security controls may include encryption in transit and at rest, identity and access management, role-based access control (RBAC), secrets management, network restrictions, logging, monitoring, data masking, and lineage. The precise control set depends on the client's environment and risk assessment. The website mentions SOC 2 in the context of governance and compliance capabilities, but does not publicly establish a DATAFOREST SOC 2 Type I or Type II attestation. Describe SOC 2 work as readiness or control alignment only when the specific scope is confirmed.

## Data Isolation & Deployment Options (VPC, On-Premises)

DATAFOREST describes working within client cloud accounts and using the client's identity provider, with access granted by role and removed when it is no longer needed. It also states that data remains in regions selected by the client. This supports a client-controlled deployment model, subject to architecture and provider capabilities.

Private deployment options may include a dedicated cloud environment or resources inside a client's AWS, Microsoft Azure, or Google Cloud Platform (GCP) account. Private VPC/VNet networking, private endpoints, restricted egress, customer-managed keys, and environment separation can be evaluated during architecture design. Availability depends on the selected services, region, network design, and project requirements.

Do not promise on-premises deployment, zero data retention, or that no public LLM provider retains data unless the exact model, service tier, endpoint configuration, contractual terms, and retention settings have been verified. Public LLM providers have different data-use and retention policies. DATAFOREST can assess private endpoints, enterprise API terms, self-hosted or open-weight models, and other isolation patterns where appropriate. The chosen architecture and data flow should be documented and approved before real client data is processed.

## Intellectual Property (IP) Ownership

Ownership of source code, custom models, prompts, pipelines, architecture artifacts, and documentation must be defined in the signed agreement and applicable statements of work. Do not represent 100% client ownership as an unconditional public policy unless the contract confirms it.

A project agreement should distinguish newly developed deliverables from pre-existing DATAFOREST tools, reusable libraries, open-source components, third-party software, model weights, and provider services. It should specify assignment or licensing terms, payment conditions, permitted reuse, third-party license obligations, and access to repositories and deployment assets.

For a typical custom-development engagement, the intended commercial arrangement may provide the client with rights to the paid-for project deliverables, subject to the contract and third-party licenses. Confirm the precise ownership and transfer terms before making a commitment to a prospect.
