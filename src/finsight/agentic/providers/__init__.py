"""Real provider adapters. All HTTP goes through an injectable ``HttpTransport`` so tests mock it.
A mocked-HTTP test proves parsing and error handling only; it never proves the live service works."""
