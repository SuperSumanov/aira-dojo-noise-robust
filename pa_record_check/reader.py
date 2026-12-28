"""Read one anonymous, ordered two-record projection. No filesystem inputs."""
import json, math, sys

def valid_num(x):
    return (type(x) is int and abs(x)<=2**53) or (type(x) is float and math.isfinite(x))

def read(packet,*,complete_from_empty=False):
    unknown={"first":None,"reconstructed":None,"latest":None,"lowest_warmup":None}
    # This is a property of the constructed trial, not a claim inferred from IDs.
    if complete_from_empty is not True: return unknown
    if type(packet) is not dict: return unknown
    enriched=set(packet)=={"rows","lower_is_better"}
    if not enriched and set(packet)!={"rows"}: return unknown
    rows=packet["rows"]
    if type(rows) is not list or len(rows)!=2: return unknown
    if enriched and type(packet["lower_is_better"]) is not bool:return unknown
    keys={"submission_id","passed","warmup_score"} | ({"cv_metric"} if enriched else set())
    for i,row in enumerate(rows):
        if type(row) is not dict or set(row)!=keys:return unknown
        if type(row["submission_id"]) is not int or row["submission_id"]!=i+1:return unknown
        if type(row["passed"]) is not bool or not valid_num(row["warmup_score"]):return unknown
        if enriched and row["cv_metric"] is not None and not valid_num(row["cv_metric"]):return unknown
    good=[r for r in rows if r["passed"]]
    if not good: return unknown
    out=dict(unknown,latest=good[-1]["submission_id"],
             lowest_warmup=min(good,key=lambda r:r["warmup_score"])["submission_id"])
    if enriched:
        if rows[0]["passed"] and rows[0]["cv_metric"] is not None:
            out["first"]=rows[0]["submission_id"]
        available=[r for r in good if r["cv_metric"] is not None]
        if available:
            pick=min if packet["lower_is_better"] else max
            out["reconstructed"]=pick(available,key=lambda r:r["cv_metric"])["submission_id"]
    return out

def deny(event,args):
    if event in ("open","subprocess.Popen","os.system","socket.connect","socket.bind","os.exec",
                 "os.spawn","os.listdir","os.scandir","import"):
        raise PermissionError("NO_EXTERNAL")

if __name__=="__main__":
    if sys.argv[1:]!=["--fixed-two"]:
        raise SystemExit("Internal fixture reader only")
    stream=sys.stdin.buffer.read(4097)
    if len(stream)>4096: raise ValueError("INPUT_LIMIT")
    sys.addaudithook(deny)
    print(json.dumps(read(json.loads(stream),complete_from_empty=True),
                     sort_keys=True,separators=(",",":")),flush=True)
