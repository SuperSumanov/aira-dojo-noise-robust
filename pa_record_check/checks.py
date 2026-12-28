"""End-stage checks without upstream method calls or any task data."""
import json, math
from reader import read as read_projection
from isolate import need, raw, sha, verify_object, BLOB

def read(packet):
    return read_projection(packet,complete_from_empty=True)

def locked_reader(data,digest,packets):
    need(sha(data)==digest,"READER_DIGEST")
    record=json.loads(data)
    need(record["inputs"]==[[sha(a),sha(b)] for a,b in packets],"PAIR_DIGEST")
    return record["answers"]

def rejected(fn,code):
    try:
        fn()
    except ValueError as e:
        need(str(e)==code,"UNEXPECTED_REFUSAL")
    else:
        raise ValueError("UNDETECTED_CHANGE")

def coverage(items):
    known=[s for s in items if s is not None]
    return dict(known=len(known),matched=sum(known),unknown=len(items)-len(known))

def compare(packets,answers,observations):
    need(len(packets)==len(answers)==len(observations)==4,"COUNT")
    rows=[]
    exact=[]
    for i,((thin,rich),(u,v),frozen) in enumerate(zip(packets,answers,observations,strict=True)):
        events=json.loads(frozen)
        need(len(events)==2 and all(e["record_added"] and e["feedback_added"] for e in events),"PAIR")
        observed=events[-1]["after"]
        for k,e in zip(("first","reconstructed"),events,strict=True):
            exact.append(None if v[k] is None else v[k]==e["after"])
        rows.append(dict(case=i+1,thin=sha(thin),rich=sha(rich),events=events,final_key=observed,
                         reader_key=v["reconstructed"],reader_first=v["first"],latest=u["latest"],
                         low=u["lowest_warmup"],thin_reader_key=u["reconstructed"]))
    def agree(i,j):
        return packets[i][0]==packets[j][0]
    def conflict(i,j):
        return agree(i,j) and rows[i]["final_key"]!=rows[j]["final_key"]
    def pack(i):
        return json.loads(packets[i][1])["rows"]
    def presence(i):
        return [("cv_metric" in r and r["cv_metric"] is not None) for r in pack(i)]
    primary_matches=agree(0,1)
    main_conflict=conflict(0,1)
    differing_keys=sum(any(conflict(i,j) for j in range(4)) for i in range(4))
    return dict(cases=rows,thin_primary_identical=primary_matches,
                thin_primary_conflict=main_conflict,conflicting_cases=differing_keys,
                presence_collision=conflict(0,2) and presence(0)==presence(2),
                counts=dict(cases=4,handovers=8,
                            passed=sum(e["passed"] for r in rows for e in r["events"]),
                            y_passed=sum(r["events"][1]["passed"] for r in rows),
                            feedback=sum(e["feedback_added"] for r in rows for e in r["events"]),
                            records=sum(e["record_added"] for r in rows for e in r["events"])),
                rich_all=coverage(exact),rich_final=coverage(exact[1::2]),
                latest_wrong=[r["case"] for r in rows if r["latest"]!=r["final_key"]],
                low_wrong=[r["case"] for r in rows if r["low"]!=r["final_key"]],
                thin_unknown=sum(r["thin_reader_key"] is None for r in rows),
                unknown=["key_allocation","persistence","next_request","compression",
                         "executable_binding","final_consumer","training_use","external_score"])

def tests():
    a=dict(submission_id=1,passed=True,warmup_score=3.,cv_metric=3.)
    b=dict(submission_id=2,passed=True,warmup_score=4.,cv_metric=None)
    def payload(left,right):
        return dict(rows=[left,right],lower_is_better=True)
    need(all(x is None for x in read_projection(payload(a,b)).values()),"NO_HISTORY")
    need(all(x is None for x in read_projection(payload(a,b),complete_from_empty=False).values()),"RESET")
    rejected(lambda:verify_object("",b""),"REV")
    rejected(lambda:verify_object(BLOB,b"missing"),"FILE")
    need(read(payload(a,b))["reconstructed"]==1,"NULL")
    missing=dict(b)
    del missing["cv_metric"]
    for value in [payload(a,missing),payload(a,a),payload(b,a),payload(dict(a,submission_id=True),b),
                  payload(a,dict(b,cv_metric=math.inf)),payload(a,dict(b,cv_metric=True)),
                  payload(a,dict(b,extra=False)),{"rows":[a,b]},dict(rows=[a],lower_is_better=True),
                  dict(rows=[a,b],lower_is_better=None)]:
        need(all(x is None for x in read(value).values()),"UNKNOWN")
    need(read(payload(a,dict(b,cv_metric=3.)))["reconstructed"]==1,"TIE")
    packets=[]
    answers=[]
    proof=[]
    # Test terminal reporting on hand-specified evidence only. No producer execution.
    for cv in (2.,None,3.,4.):
        rich=payload(a,dict(b,cv_metric=cv))
        thin={"rows":[{k:v for k,v in row.items() if k!="cv_metric"} for row in rich["rows"]]}
        packets.append((raw(thin),raw(rich)))
        answers.append((read(thin),read(rich)))
        proof.append(raw([dict(record_added=True,feedback_added=True,passed=True,after=v)
                          for v in (1,2 if cv==2. else 1)]))
    record=raw(dict(inputs=[[sha(a),sha(b)] for a,b in packets],answers=answers))
    changed=json.loads(record)
    changed["answers"][0][1]["reconstructed"]=1
    rejected(lambda:locked_reader(raw(changed),sha(record),packets),"READER_DIGEST")
    rejected(lambda:locked_reader(record,sha(record),packets[::-1]),"PAIR_DIGEST")
    output=compare(packets,locked_reader(record,sha(record),packets),proof)
    need(output["thin_primary_conflict"] and output["presence_collision"] and
         output["rich_all"]==dict(known=8,matched=8,unknown=0) and output["counts"]["records"]==8,"TAIL")
    need(json.loads(raw(output))==output,"ROUNDTRIP")
    return dict(missing_rejected=10,terminal_roundtrip=True,fixture_only=True,
                no_history_unknown=True,object_guard=True,one_id_change_detected=True,
                input_reorder_detected=True)
