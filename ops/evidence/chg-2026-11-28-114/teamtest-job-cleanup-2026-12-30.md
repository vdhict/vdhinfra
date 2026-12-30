# Cleanup of the one-off screen test Job (read 2026-12-30 about 01:45 CET)

Measured with the read gate in namespace family-ai, before the manifest was removed.

- `owui-schermtest-5`: Job Failed (some test cases failed). Last result line of the Job log:
  `probe_run result=cleanup class=pass probe_exit=0`.
  `pass` is only printed when, per data path, no own item of a test account is left, the account is deleted and no
  account with the test prefix remains in Open WebUI (`opruimen()` in the removed `schermtest_tijdelijk.py`).
- `owui-voortgang-testid-install` stays: the progress function it installed on the two test models is still there and
  the Job manifest is the way back (ACTION=rollback). It goes only after that function is rolled back.
- The standing ingress rule of Open WebUI is `network-policies/app/open-webui.yaml` (two gateways on 8080), next to
  the namespace `default-deny`. Removing the two temporary policies of the screen test only closes their own extra way in.
  `hack/family-ai/test_open_webui_ingress.py` guards that rule.
