"""Retrieving secrets from the configured credential provider."""

from nbkp.credentials.retrieval import (
    CommandFn,
    CredentialCache,
    CredentialError,
    CredentialErrorKind,
    CredentialFn,
    CredentialPrefetch,
    PromptFn,
    PromptNotSuppliedError,
    build_credential_fn,
    collect_credential_uses,
    is_prefetchable,
    prefetch_count,
    prefetch_credentials,
    retrieve_credential,
    run_captured,
)

__all__ = [
    "CommandFn",
    "CredentialCache",
    "CredentialError",
    "CredentialErrorKind",
    "CredentialFn",
    "CredentialPrefetch",
    "PromptFn",
    "PromptNotSuppliedError",
    "build_credential_fn",
    "collect_credential_uses",
    "is_prefetchable",
    "prefetch_count",
    "prefetch_credentials",
    "retrieve_credential",
    "run_captured",
]
