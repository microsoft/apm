import json, sys
for line in open(sys.argv[1]):
    r = json.loads(line)
    print(f'##### {r["scenario"]} [{r["bin"]}] argv={" ".join(r["argv"])} rc={r["rc"]} printed_steps={r["printed_steps_found"]}')
    if r.get("edited"):
        print("   edited script:", r["edited"].split("/w/")[-1] if "/w/" in r["edited"] else r["edited"][-80:])
    out = (r["stdout"] + r["stderr"]).strip().replace("\n", " | ")
    print("   output:", out[-900:])
    print("   uninstall delta:", json.dumps(r["uninstall_delta"]))
    p = r.get("printed")
    if p:
        short = lambda s: s.split("/elsewhere/")[-1] if "/elsewhere/" in s else s.split("/home/")[-1]
        print("   PRINTED delete files:", [short(x) for x in p["delete_files"]])
        print("   PRINTED delete folders:", [short(x) for x in p["delete_folders"]])
        print("   PRINTED keep changed:", p["keep_changed"] and short(p["keep_changed"]))
        print("   PRINTED remove handlers:", [(short(c), pl) for c, pl in p["remove_handlers"]])
        print("   after steps delta vs before:", json.dumps(r["after_steps_delta_vs_before"]))
        for k, v in r["after_steps_json"].items():
            print(f"   after steps {k}: {v.strip()[:300]}")
