"""Use the operating system's trusted certificate store.

Certificate verification remains enabled. This supports Windows system
certificates without disabling TLS verification or bypassing robots policy.
"""
import truststore

truststore.inject_into_ssl()
