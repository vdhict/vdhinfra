#!/usr/bin/env python3
"""bucket_settings.py against a fake mc with made-up settings. No server, no cluster."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                      "kubernetes/main/apps/minio-canary/bucket-settings/app/bucket_settings.py")
FAKE = '''#!%s
import json, os, sys, zipfile
_, _, kind, verb, alias, *rest = sys.argv[1:]
state = os.path.join(os.environ["FAKE"], alias + "." + kind + ".json")
if verb == "export":
    if not os.path.exists(state):
        print("made-up-secret-value", file=sys.stderr); sys.exit(1)
    with zipfile.ZipFile(alias + "-x.zip", "w") as z:
        for n, v in json.load(open(state)).items():
            z.writestr(n, v)
else:
    with zipfile.ZipFile(rest[0]) as z:
        json.dump({n: z.read(n).decode() for n in z.namelist()}, open(state, "w"))
''' % sys.executable

BUCKET = {"alpha/bucket-encryption.xml": "<S><A>AES256</A></S>", "alpha/lifecycle.xml": "<L><D>7</D></L>",
          "beta/policy.json": '{"Version": "1", "Statement": []}'}
IAM = {"iam-assets/users.json": '{"demo": {"secretKey": "made-up-secret-value"}}'}


def policy(actions, resource=None):
    statement = {"Effect": "Allow", "Action": actions.split()}
    if resource:
        statement["Resource"] = [resource]
    return {"Version": "2012-10-17", "Statement": [statement]}


# The six as silo-pkg v3.17.5 defines them, written out here so the script is not tested against itself.
TABLES = "arn:aws:s3tables:::*"
BUILT_INS = {
    "consolereadonly": policy("s3:GetBucketLocation s3:GetObject s3:ListBucket", "arn:aws:s3:::*"),
    "tablesAdmin": policy("s3tables:*", TABLES),
    "iamAdmin": policy(" ".join("admin:" + a for a in (
        "CreateUser DeleteUser ListUsers EnableUser DisableUser GetUser AddUserToGroup RemoveUserFromGroup GetGroup "
        "ListGroups EnableGroup DisableGroup CreatePolicy DeletePolicy GetPolicy AttachUserOrGroupPolicy "
        "UpdatePolicyAssociation ListUserPolicies CreateServiceAccount UpdateServiceAccount RemoveServiceAccount "
        "ListServiceAccounts ListTemporaryAccounts ExportIAM ImportIAM").split())),
    "infraAdmin": policy(" ".join("admin:" + a for a in (
        "ServerUpdate ServiceRestart ServiceStop ServiceFreeze ServiceCordon ServerInfo StorageInfo ConfigUpdate Heal "
        "ForceUnlock Decommission Rebalance SetBucketQuota GetBucketQuota SetTier ListTier LicenseInfo DataUsageInfo "
        "ImportBucketMetadata ExportBucketMetadata StartBatchJob ListBatchJobs DescribeBatchJob CancelBatchJob "
        "GenerateBatchJob InventoryControl ClusterInfo PoolList PoolInfo NodeList NodeInfo SetInfo DriveList "
        "DriveInfo").split())),
}
READ = ("GetWarehouse GetWarehouseEncryption GetWarehouseMaintenanceConfiguration GetWarehousePolicy ListWarehouses "
        "GetNamespace ListNamespaces GetTable ListTables GetTableData GetTableEncryption "
        "GetTableMaintenanceConfiguration GetTableMaintenanceJobStatus GetTableMetadataLocation GetTablePolicy GetView "
        "ListViews GetConfig TableMetrics")
WRITE = ("UpdateNamespaceProperties PutTableData CreateTable UpdateTable UpdateTableMetadataLocation RenameTable "
         "RegisterTable CreateView UpdateView RenameView DeleteView RegisterView")
BUILT_INS["tablesReadOnly"] = policy(" ".join("s3tables:" + a for a in READ.split()), TABLES)
BUILT_INS["tablesReadWrite"] = policy(" ".join("s3tables:" + a for a in (READ + " " + WRITE).split()), TABLES)


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.mc = os.path.join(self.dir, "mc")
        with open(self.mc, "w") as f:
            f.write(FAKE)
        os.chmod(self.mc, 0o700)
        self.state("old", "bucket", BUCKET)
        self.state("old", "iam", IAM)

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, alias, kind, data):
        with open(os.path.join(self.dir, f"{alias}.{kind}.json"), "w") as f:
            json.dump(data, f)

    def run_it(self, *args):
        r = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True,
                           env={**os.environ, "MC": self.mc, "FAKE": self.dir})
        self.assertNotIn("made-up-secret-value", r.stdout + r.stderr)
        return r.returncode, r.stdout

    def test_round_trip(self):
        out = os.path.join(self.dir, "out")
        self.assertEqual(self.run_it("export", "old", out)[0], 0)
        self.assertEqual(os.stat(os.path.join(out, "iam-info.zip")).st_mode & 0o777, 0o600)
        self.assertEqual(self.run_it("import", "new", out)[0], 0)
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual((code, "SETTINGS=PASS" in text), (0, True), text)

    def test_missing_and_changed_are_named(self):
        self.state("new", "bucket", {"alpha/lifecycle.xml": "<L><D>8</D></L>", "beta/policy.json": BUCKET["beta/policy.json"]})
        self.state("new", "iam", IAM)
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual(code, 1)
        self.assertIn("bucket missing: alpha/bucket-encryption.xml", text)
        self.assertIn("bucket differs: alpha/lifecycle.xml", text)

    def test_layout_and_order_do_not_count(self):
        self.state("new", "bucket", {**BUCKET, "alpha/lifecycle.xml": "<L>\n <D>7</D>\n</L>\n",
                                     "beta/policy.json": '{"Statement":[],"Version":"1"}'})
        self.state("new", "iam", IAM)
        self.assertEqual(self.run_it("compare", "old", "new")[0], 0)

    def test_unreachable_and_empty_fail_closed(self):
        self.assertEqual(self.run_it("compare", "old", "gone")[0], 2)
        self.state("old", "bucket", {})
        self.assertEqual(self.run_it("inventory", "old")[0], 2)
        self.assertEqual(self.run_it("compare", "old", "old")[0], 64)

    def test_server_write_times_do_not_count(self):
        for alias, stamp in (("old", "2026-01-01T00:00:00Z"), ("new", "2026-01-02T00:00:00Z")):
            self.state(alias, "bucket", {**BUCKET, "alpha/lifecycle.xml":
                       f"<L><D>7</D><ExpiryUpdatedAt>{stamp}</ExpiryUpdatedAt></L>"})
            self.state(alias, "iam", {**IAM, "iam-assets/user_mappings.json":
                       json.dumps({"demo": {"version": 1, "policy": "p", "updatedAt": stamp}})})
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual(code, 0, text)

    def test_differences_name_the_fields_never_values_or_identities(self):
        self.state("new", "bucket", {**BUCKET, "alpha/lifecycle.xml": "<L><D>8</D></L>"})
        self.state("new", "iam", {"iam-assets/users.json": '{"demo": {"secretKey": "other-made-up"}}'})
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual(code, 1)
        self.assertIn("bucket differs: alpha/lifecycle.xml [D]\n", text)
        self.assertIn("iam differs: iam-assets/users.json [secretKey changed]\n", text)
        for hidden in ("demo", "other-made-up"):
            self.assertNotIn(hidden, text)

    def test_policy_lists_are_sets_but_values_still_count(self):
        one = {"Version": "1", "Statement": [{"Effect": "Allow", "Action": ["a", "b"], "Resource": ["r1", "r2"]},
                                            {"Effect": "Deny", "Action": ["c"], "Resource": ["r1"]}]}
        two = {"Version": "1", "Statement": [{"Effect": "Deny", "Action": ["c"], "Resource": ["r1"]},
                                            {"Effect": "Allow", "Action": ["b", "a"], "Resource": ["r2", "r1"]}]}
        for alias, doc in (("old", one), ("new", two)):
            self.state(alias, "bucket", {**BUCKET, "beta/policy.json": json.dumps(doc)})
            self.state(alias, "iam", {"iam-assets/policies.json": json.dumps({"demo": doc})})
        self.assertEqual(self.run_it("compare", "old", "new")[0], 0)
        two["Statement"][1]["Action"] = ["a"]
        self.state("new", "iam", {"iam-assets/policies.json": json.dumps({"demo": two})})
        self.assertEqual(self.run_it("compare", "old", "new")[0], 1)

    def test_write_times_only_at_the_item_field(self):
        for alias, stamp in (("old", "x"), ("new", "y")):
            self.state(alias, "bucket", BUCKET)
            self.state(alias, "iam", {"iam-assets/groups.json": json.dumps({"updatedAt": {"status": stamp}})})
        self.assertEqual(self.run_it("compare", "old", "new")[0], 1)

    def test_difference_says_added_removed_or_changed(self):
        self.state("new", "bucket", BUCKET)
        self.state("old", "iam", {"iam-assets/svcaccts.json": '{"demo": {"status": "on"}}',
                                  "iam-assets/user_mappings.json": '{"demo": {"version": 0, "policy": "p"}}'})
        self.state("new", "iam", {"iam-assets/svcaccts.json": '{"demo": {"status": "off", "claims": {"sa-policy": "made-up-secret-value"}}}',
                                  "iam-assets/user_mappings.json": '{"demo": {"version": 2, "policy": "p"}}'})
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual(code, 1)
        self.assertIn("iam differs: iam-assets/svcaccts.json [claims added(sa-policy),status changed]\n", text)
        self.assertIn("iam differs: iam-assets/user_mappings.json [version 0>2]\n", text)

    def test_mapping_version_0_to_1_and_target_only_policies_pass(self):
        self.state("new", "bucket", BUCKET)
        self.state("old", "iam", {"iam-assets/user_mappings.json": '{"demo": {"version": 0, "policy": "p"}}',
                                  "iam-assets/policies.json": '{"demo": {"Version": "1"}}'})
        self.state("new", "iam", {"iam-assets/user_mappings.json": '{"demo": {"version": 1, "policy": "p"}}',
                                  "iam-assets/policies.json": json.dumps({"demo": {"Version": "1"}, "iamAdmin": BUILT_INS["iamAdmin"]})})
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual(code, 0, text)
        self.assertIn("iam note: 1 Silo built-in policies on one side only\n", text)
        self.state("new", "iam", {"iam-assets/user_mappings.json": '{"demo": {"version": 2, "policy": "p"}}',
                                  "iam-assets/policies.json": '{}'})
        code, text = self.run_it("compare", "old", "new")
        self.assertEqual(code, 1)
        self.assertIn("policies.json [item removed]", text)
        self.assertIn("user_mappings.json [version 0>2]", text)

    def test_claims_the_old_server_never_exports_pass_only_when_built_in(self):
        self.state("new", "bucket", BUCKET)
        old = {"demo": {"parent": "u", "claims": None, "sessionPolicy": None}}
        self.state("old", "iam", {"iam-assets/svcaccts.json": json.dumps(old)})
        built_in = {"accessKey": "demo", "parent": "u", "sa-policy": "inherited-policy"}
        for claims, want in ((built_in, 0), (dict(built_in, parent="other"), 1), (dict(built_in, accessKey="x"), 1),
                             (dict(built_in, **{"sa-policy": "embedded-policy"}), 1), (dict(built_in, extra="y"), 1),
                             ({"parent": "u"}, 1)):
            self.state("new", "iam", {"iam-assets/svcaccts.json": json.dumps({"demo": dict(old["demo"], claims=claims)})})
            code, text = self.run_it("compare", "old", "new")
            self.assertEqual(code, want, text)

    def test_type_change_names_the_types(self):
        self.state("new", "bucket", BUCKET)
        self.state("old", "iam", {"iam-assets/svcaccts.json": '{"demo": {"claims": null}}'})
        self.state("new", "iam", {"iam-assets/svcaccts.json": '{"demo": {"claims": {"sa-policy": "made-up-secret-value"}}}'})
        code, text = self.run_it("compare", "old", "new")
        self.assertIn("[claims changed NoneType>dict(sa-policy)]", text)

    # The way back: source is Silo (writes mapping format 1, has its own built-ins), target is the old MinIO.
    def back(self, silo, minio):
        self.state("new", "bucket", BUCKET)
        self.state("new", "iam", silo)
        self.state("old", "iam", minio)
        return self.run_it("compare", "new", "old")

    def test_way_back_format_1_to_0_and_silo_built_ins_pass(self):
        doc = {"Version": "1"}
        silo = {"iam-assets/policies.json": json.dumps({"demo": doc, "readonly": doc, **BUILT_INS}),
                "iam-assets/user_mappings.json": '{"demo": {"version": 1, "policy": "demo"}}'}
        minio = {"iam-assets/policies.json": json.dumps({"demo": doc, "readonly": doc}),
                 "iam-assets/user_mappings.json": '{"demo": {"version": 0, "policy": "demo"}}'}
        code, text = self.back(silo, minio)
        self.assertEqual(code, 0, text)
        self.assertIn("iam note: 6 Silo built-in policies on one side only\n", text)

    def test_way_back_real_loss_still_fails(self):
        doc = {"Version": "1"}
        minio = {"iam-assets/policies.json": json.dumps({"demo": doc}),
                 "iam-assets/user_mappings.json": '{"demo": {"version": 0, "policy": "demo"}}'}
        same = dict(minio, **{"iam-assets/user_mappings.json": '{"demo": {"version": 1, "policy": "demo"}}'})
        for name, value, want in (
                # made on Silo after the switch, not on MinIO: any name that is not a Silo built-in
                ("policies.json", {"demo": doc, "made-after-switch": doc}, "policies.json [item removed]"),
                ("policies.json", {"demo": doc, "iamadmin": doc}, "policies.json [item removed]"),
                ("policies.json", {"demo": doc, "readwrite": doc}, "policies.json [item removed]"),
                ("policies.json", {}, "policies.json [item added]"),
                ("user_mappings.json", {"demo": {"version": 1, "policy": "iamAdmin"}}, "[policy changed]"),
                ("user_mappings.json", {"demo": {"version": 2, "policy": "demo"}}, "[version 2>0]"),
                ("user_mappings.json", {"demo": {"version": True, "policy": "demo"}}, "[version changed"),
                ("user_mappings.json", {"demo": {"version": 1, "policy": "demo"}, "late": {"policy": "demo"}},
                 "user_mappings.json [item removed]")):
            code, text = self.back(dict(same, **{f"iam-assets/{name}": json.dumps(value)}), minio)
            self.assertEqual(code, 1, text)
            self.assertIn(want, text)

    def test_way_back_claims_silo_builds_pass_only_when_exact(self):
        account = {"parent": "u", "claims": None, "sessionPolicy": None}
        built_in = {"accessKey": "demo", "parent": "u", "sa-policy": "inherited-policy"}
        for claims, want in ((built_in, 0), (dict(built_in, parent="other"), 1), (dict(built_in, extra="y"), 1)):
            code, text = self.back({"iam-assets/svcaccts.json": json.dumps({"demo": dict(account, claims=claims)})},
                                   {"iam-assets/svcaccts.json": json.dumps({"demo": account})})
            self.assertEqual(code, want, text)

    def built_in_case(self, silo_policies, mappings=None, kind="user_mappings.json"):
        """Way back: Silo has the built-ins, MinIO does not; the same mappings on both sides."""
        files = {kind: json.dumps(mappings)} if mappings else {}
        doc = {"Version": "1"}
        silo = {"policies.json": json.dumps({"demo": doc, **silo_policies}), **files}
        minio = {"policies.json": json.dumps({"demo": doc}), **files}
        return self.back(*({f"iam-assets/{n}": v for n, v in side.items()} for side in (silo, minio)))

    def test_changed_built_in_on_one_side_fails(self):
        for name, document in BUILT_INS.items():
            actions = document["Statement"][0]["Action"]
            for changed in (dict(document, Statement=[dict(document["Statement"][0], Action=actions + ["s3:*"])]),
                            dict(document, Statement=[dict(document["Statement"][0], Effect="Deny")]),
                            dict(document, Statement=document["Statement"] * 2),
                            dict(document, Statement=[dict(document["Statement"][0], Resource=["arn:aws:s3:::x"])])):
                code, text = self.built_in_case({name: changed})
                self.assertEqual(code, 1, f"{name}: {text}")
                self.assertIn("policies.json [item removed]", text)

    def test_built_in_as_the_server_may_write_it_passes(self):
        document = BUILT_INS["infraAdmin"]
        statement = dict(document["Statement"][0], Sid="", Resource=[],
                         Action=list(reversed(document["Statement"][0]["Action"])))
        code, text = self.built_in_case({**BUILT_INS, "infraAdmin": dict(document, Statement=[statement])})
        self.assertEqual(code, 0, text)

    def test_attached_built_in_on_one_side_fails(self):
        for kind in ("user_mappings.json", "group_mappings.json", "stsuser_mappings.json"):
            for attached in ("iamAdmin", "demo,iamAdmin"):
                code, text = self.built_in_case(BUILT_INS, {"who": {"version": 1, "policy": attached}}, kind)
                self.assertEqual(code, 1, f"{kind} {attached}: {text}")
                self.assertIn("policies.json [item removed]", text)
                self.assertNotIn("who", text)
            code, text = self.built_in_case(BUILT_INS, {"who": {"version": 1, "policy": "demo"}}, kind)
            self.assertEqual(code, 0, text)

    def test_inventory_counts(self):
        code, text = self.run_it("inventory", "old")
        self.assertEqual(code, 0)
        self.assertIn("bucket lifecycle.xml: 1 in alpha", text)


if __name__ == "__main__":
    unittest.main()
