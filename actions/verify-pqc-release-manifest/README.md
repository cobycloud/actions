# Verify a PQC release manifest

This opt-in gate requires an ML-DSA-65 signature and binds it to the artifact's SHA-256 digest, filename, project, and release. Both jobs need Python 3.11+ and an OpenSSL installation with ML-DSA-65 support, such as OpenSSL 3.5. The existing provenance checks continue to run in the normal release workflow.

On a trusted release runner, use `release_manifest.py sign` with the artifact, expected project and immutable release identity, the two output paths, and the ML-DSA-65 private PEM. For verification, supply the same expected metadata from the consumer's trusted configuration, and provision the trusted public PEM independently of the artifact download. The accompanying public key, project, or release string from the artifact bundle cannot establish trust.

Run `verify-pqc-release-manifest` after download and before the first deployment, extraction, or execution step that consumes the authenticated artifact. The action fails for missing files, mismatching metadata or bytes, incompatible keys, or invalid signatures. Roll out new verifier trust before rotating the signer.
