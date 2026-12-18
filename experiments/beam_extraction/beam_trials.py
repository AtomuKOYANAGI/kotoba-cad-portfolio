import getpass
import json
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

root = Path(__file__).resolve().parent
groups = [
    ["length_mm","youngs_modulus_mpa","total_force_n"],
    ["width_min_mm","width_max_mm","height_min_mm","height_max_mm"],
    ["deflection_limit_mm","stress_limit_mpa"]
]
cases = [
("長さ200 mm、ヤング率205 GPa、全長等分布荷重の合計100 N。幅と高さは各5〜50 mm。たわみ上限0.20 mm、曲げ応力上限43 MPa。",[200,205000,100,5,50,5,50,0.2,43]),
("長さ0.3 m、ヤング率70 GPa、全長等分布荷重の合計0.15 kN。幅1〜3 cm、高さ2〜4 cm。許容たわみ300 μm、許容曲げ応力0.06 GPa。",[300,70000,150,10,30,20,40,0.3,60]),
("密度7850 kg/m³、ポアソン比0.3。高さ8〜40 mm、幅5〜25 mm。梁長180 mm、ヤング率210000 MPa。全長等分布荷重の合計90 N。曲げ応力は50 MPa以下、たわみは0.15 mm以下。",[180,210000,90,5,25,8,40,0.15,50]),
("梁長200 mmを250 mmに訂正。ヤング率205 GPa。全長等分布荷重の合計100 Nを80 Nに変更。幅6〜28 mm、高さ10〜45 mm。たわみ上限0.2 mmを0.1 mmに変更。曲げ応力上限43 MPa。",[250,205000,80,6,28,10,45,0.1,43]),
("長さ150 mm、ヤング率70 GPa。全長等分布荷重の合計は未定。高さ10〜30 mm、幅は下限5 mmのみ決定。たわみ上限0.25 mm。許容曲げ応力は未定。",[150,70000,None,5,None,10,30,0.25,None])
]
all_fields = sum(groups, [])
def query(order, fields, key):
    prompt = "片持ち梁の注文から指定項目をJSONで抽出。項目名の単位に換算。訂正後を採用し未指定はnull。値は数値またはnull。項目="+",".join(fields)+"。注文="+order
    schema = dict(type="object",properties={f:{"type":["number","null"]} for f in fields},required=fields,additionalProperties=False)
    headers = {"Content-Type":"application/json"}
    if key:
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers["Authorization"] = "Bearer "+key
        headers["User-Agent"] = "Language-to-AutoCAD/1.0"
        data = dict(model="openai/gpt-oss-120b",messages=[dict(role="user",content=prompt)],temperature=0,reasoning_effort="low",max_completion_tokens=1500,response_format=dict(type="json_object"))
    else:
        url = "http://127.0.0.1:11434/api/generate"
        data = dict(model="qwen2.5-coder:7b",prompt=prompt,format=schema,stream=False,options=dict(temperature=0,num_ctx=2048,num_predict=240))
    request = urllib.request.Request(url,json.dumps(data).encode(),headers)
    with urllib.request.urlopen(request,timeout=180) as response:
        result = json.load(response)
    return json.loads(result["choices"][0]["message"]["content"] if key else result["response"])

def main():
    remote = "groq" in sys.argv
    key = None
    if remote:
        if input("Groq 120B - 5 test requests. Confirm FREE plan only. Type YES to continue: ").strip()!="YES":
            return
        key = getpass.getpass("Groq API key (hidden), then Enter: ").strip()
        if not key:
            return
    path = root / ("groq_trials.jsonl" if remote else "local_trials.jsonl")
    done = set()
    if path.exists():
        for line in path.read_text(encoding="utf8").splitlines():
            item=json.loads(line)
            if "error" not in item:
                done.add((item["case"],item["mode"]))
    for i,(order,truth) in enumerate(cases,1):
        modes = ["120B"] if remote else (["full","split"] if i%2 else ["split","full"])
        for mode in modes:
            if (i,mode) in done:
                continue
            row=dict(case=i,mode=mode,values={})
            start=time.monotonic()
            try:
                for fields in groups if mode=="split" else [all_fields]:
                    values=query(order,fields,key)
                    row["values"].update({f:values[f] for f in fields})
                row["wrong"]=[f for f,t in zip(all_fields,truth) if row["values"][f]!=t]
            except Exception as exc:
                if isinstance(exc, urllib.error.HTTPError):
                    body = exc.read().decode(errors="replace")
                    row["http_detail"] = body.replace(key, "[hidden]")[:300] if key else ""
                    print(row["http_detail"])
                row["error"]=type(exc).__name__+" "+str(getattr(exc,"code",""))
            row["seconds"]=round(time.monotonic()-start,2)
            with path.open("a",encoding="utf8") as out:
                print(json.dumps(row),file=out)
            print(i,mode,row.get("wrong",row.get("error")),row["seconds"],flush=True)
            if remote and "error" in row:
                return
if __name__=="__main__":
    main()

