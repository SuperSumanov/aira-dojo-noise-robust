"""Independent arithmetic on synthetic paid-session projections. No upstream code or inputs."""
from math import isfinite
import json


def need(condition, code):
    if not condition:
        raise ValueError(code)


def amount(x):
    return type(x) in (int,float) and isfinite(x) and x>=0


def label(x):
    return type(x) is int and x>0


def equal(a,b):
    return json.dumps(a,sort_keys=True,allow_nan=False)==json.dumps(b,sort_keys=True,allow_nan=False)


def observed_sources(values, known):
    """The emitter visits each previous submission once, in increasing order."""
    need(type(values) is list,354)
    previous=0
    for item in values:
        need(type(item) is list and len(item)==2,354)
        sid,mode=item
        need(label(sid) and sid in known and sid>previous and mode in ("direct","summary"),354)
        previous=sid
        yield sid,mode


def as_of(events, order):
    """Inclusive logical cutoff. Never read retrospective attempt objects or later rows."""
    need(label(order) and order<=len(events),350)
    visible={}
    pending=set()
    start=0.
    last_request=None
    for i,e in enumerate(events[:order],1):
        need(e["run"]=="sample" and label(e["order"]) and e["order"]==i
             and e["event"]=="v"+str(i) and e["start"]==start
             and amount(e["cost"]) and e["at"]==start+e["cost"],351)
        start=e["at"]
        if e["kind"]=="feedback_appended":
            sid=e["submission"]
            need(label(sid) and sid not in pending,352)
            pending.add(sid)
        if e["kind"]=="request":
            current=[]
            for sid,mode in observed_sources(e["observed"],pending):
                row=dict(source=sid,mode=mode)
                current.append(row)
                visible.setdefault(sid,dict(order=i,at=start,via=e["operator"],**row))
            last_request=dict(order=i,at=start,operator=e["operator"],sources=current)
    return dict(order=order,paid_s=start,feedback_logged=sorted(pending),
                first_delivery=list(visible.values()),last_request=last_request)


def cache_check(prior, current, last_use):
    """An existing artifact can only earn a synthetic discount after a paid live recheck.
    No stable PA cache is implied. Non-verified states cannot be treated as free reuse.
    """
    need(amount(last_use),401)
    if prior is None or current is None:
        return "unknown"
    keys={"run","tree","dependencies","parameters","seed","environment","entry","artifact","epoch"}
    required_before=keys|{"observed","complete","drained"}
    required_after=keys|{"at","expires","permitted","present","checked","check_cost"}
    for rec,fields in ((prior,required_before),(current,required_after)):
        need(type(rec) is dict and set(rec)<=fields,402)
        if any(rec.get(k) is None for k in fields):
            return "unknown"
        for k in keys:
            if k in ("seed","epoch"):
                need(type(rec[k]) is int and rec[k]>=0,402)
            else:
                need(type(rec[k]) is str and bool(rec[k]),402)
    need(all(amount(v) for v in (prior["observed"],current["at"],current["expires"],current["check_cost"])),402)
    need(prior["observed"]<current["at"]<=last_use,403)
    flags=[prior["complete"],prior["drained"],current["permitted"],current["present"],current["checked"]]
    need(all(type(f) is bool for f in flags),402)
    if not all(flags) or last_use>=current["expires"] or any(prior[k]!=current[k] for k in keys):
        return "denied"
    return "verified" if current["check_cost"]>0 else "unknown"


def verify(doc, *, deadline, call_limit, attempt_limit):
    """Recalculate costs, clocks and receipt ordering. Does not infer missing evidence."""
    need(amount(deadline) and label(attempt_limit) and type(call_limit) is int and call_limit>=0,300)
    events,attempts=doc["events"],doc["attempts"]
    need(events and events[-1]["kind"]=="stop" and events[-1]["reason"]==doc["end"],301)
    paid=native=edit=wall=0.
    sent=ordinary=receipts=closes=0
    session=None
    boundary={}
    handoffs={}
    windows=restores=0
    expected=(1,1)
    pending=None
    exposed={}
    by_id={}
    recorded=set()
    for order,e in enumerate(events,1):
        k=e["kind"]
        need(e["run"]=="sample" and label(e["order"]) and e["order"]==order and e["event"]=="v"+str(order),302)
        need(label(e["episode"]) and label(e["attempt"]),303)
        need(amount(e["start"]) and amount(e["at"]) and amount(e["cost"])
             and e["start"]==paid and e["at"]==paid+e["cost"],304)
        paid=e["at"]
        if k in {"window_entry","request_boundary","request","handoff","feedback_appended",
                 "close_after_deadline","stop"}:
            need(e["cost"]==0,338)
        if k=="checkpoint":need(type(e["post_receipt"]) is bool,339)
        if k=="window_entry":
            windows+=1
            session=(e["episode"],e["attempt"])
            need(session==expected and pending is None and closes==receipts,305)
            edit=wall=0.
            last_change=None
            need(e["session_s"]==native and e["edit_s"]==edit and e["edit_wall_s"]==wall,306)
        else:
            need(session==(e["episode"],e["attempt"]),307)
        if k=="request_boundary":
            need(e["remaining"]==deadline-paid,308)
            if last_change is not None:need(e["tree"]==last_change["tree"],355)
            boundary[order]=dict(paid_s=paid,session_s=native,edit_s=edit,edit_wall_s=wall,
                episode=session[0],attempt=session[1],deadline=deadline,
                calls_left=call_limit-sent,attempts_left=attempt_limit-receipts)
        if k=="request":
            need(paid<deadline and pending is None and sent<call_limit,309)
            sent+=1
            need(label(e["call"]) and e["call"]==sent and e["operator"] in ("agent_turn","compact"),310)
            ordinary+=int(e["operator"]=="agent_turn")
            if e["operator"]=="agent_turn":need(order-1 in boundary,340)
            pending=("call",paid,e["operator"])
            for source,method in observed_sources(e["observed"],by_id):
                key=exposed.setdefault(source,dict(first_delivery=paid,delivery_via=
                    "compact" if e["operator"]=="compact" else "ordinary",
                    ordinary_delivery=None,ordinary_mode=None))
                if e["operator"]=="agent_turn" and key["ordinary_delivery"] is None:
                    key.update(ordinary_delivery=paid,ordinary_mode=method)
        if k=="queue":
            need(pending and pending[0]=="call" and events[order-2]["kind"]=="request",312)
        if k=="generate":
            need(pending and events[order-2]["kind"]=="queue",312)
            model=paid-pending[1]
            if pending[2]=="compact":native+=model
        if k=="trace":
            need(pending and pending[0]=="call" and events[order-2]["kind"]=="generate"
                 and label(e["call"]) and e["call"]==sent and e["operator"]==pending[2],313)
        if k=="tool":
            need(pending and pending[0]=="call" and pending[2]=="agent_turn"
                 and events[order-2]["kind"]=="trace",314)
            last_change=e
        if k=="checkpoint" and e["post_receipt"] is False:
            need(pending and pending[0]=="call" and events[order-2]["kind"] in ("trace","tool"),315)
            if pending[2]=="agent_turn":
                dt=e["start"]-pending[1]
                edit+=max(0.,dt-model)
                wall+=dt
                native+=dt
            pending=None
        if k=="handoff":
            need(pending is None and receipts<attempt_limit and paid<deadline and
                 e["edit_s"]==edit and e["edit_wall_s"]==wall and e["session_s"]==native,316)
            need((e["trigger"]=="explicit" and type(e["submit_index"]) is int and e["submit_index"]>=0) or
                 (e["trigger"] in ("active_edit","wall","turn_limit") and e["submit_index"] is None),317)
            if last_change is not None:need(e["tree"]==last_change["tree"],355)
            need(session not in handoffs,356)
            handoffs[session]=e
            pending=("eval",paid,e)
            timeout=False
            drained=True
        if k in ("prepare","execute","cancel","drain","assess","receipt_sync","feedback_appended"):
            need(pending and pending[0]=="eval",318)
            before=events[order-2]["kind"]
            previous={"prepare":"handoff","execute":"prepare","cancel":"execute","drain":"cancel",
                      "assess":"drain" if timeout else "execute","receipt_sync":"assess",
                      "feedback_appended":"receipt_sync"}[k]
            need(before==previous,319)
            if k=="execute":
                need(type(e["timed_out"]) is bool,320)
                timeout=e["timed_out"]
                drained=not timeout
            if k=="cancel":need(timeout,321)
            if k=="drain":drained=e["proven"]
            if k=="assess":
                need(drained is True,322)
                native+=paid-pending[1]
            if k=="receipt_sync":
                need(label(e["submission"]) and e["submission"]==receipts+1,323)
            if k=="feedback_appended":
                receipts+=1
                need(label(e["submission"]) and e["submission"]==receipts and
                     e["session_s"]==native and len(attempts)>=receipts,324)
                a=attempts[receipts-1]
                need(label(a["submission"]) and a["submission"]==receipts and
                     label(a["episode"]) and label(a["attempt"]) and
                     session==(a["episode"],a["attempt"]) and a["trigger_at"]==pending[1] and
                     a["trigger"]==pending[2]["trigger"] and a["tree"]==pending[2]["tree"] and
                     equal(a["submit_index"],pending[2]["submit_index"]) and
                     a["feedback_appended"]==paid and a["timed_out"] is timeout and
                     a["drained"] is True and a["passed"] is e["passed"] and type(a["passed"]) is bool
                     and a["session_s"]==native and a["edit_s"]==edit and a["edit_wall_s"]==wall,325)
                need(a["previous_submission"]==(receipts-1 if receipts>1 else None)
                     and a["git_parent"]==(attempts[receipts-2]["tree"] if receipts>1 else None),326)
                # This fixture has no separate bug veto after a valid execution.
                need(a["graded"] is a["passed"] and not (timeout and a["graded"]),341)
                if last_change is not None:
                    need(a["derived_from"]==last_change["derived_from"],355)
                by_id[receipts]=a
                expected=(session[0]+1,1) if a["passed"] else (session[0],session[1]+1)
                pending=("post",receipts)
        if k=="checkpoint" and e["post_receipt"] is True:
            need(pending and pending[0]=="post" and pending[1]==closes+1,327)
            closes+=1
            a=by_id[closes]
            need(a["closed_at"]==paid and a["left"]==deadline-paid and
                 a["fresh_evaluation"] is (a["graded"] is True and not a["timed_out"] and paid<deadline),328)
            recorded.add(closes)
            pending=None
        if k=="resume":
            restores+=1
            need(pending is None and events[order-2]["kind"]=="checkpoint" and
                 events[order-2]["post_receipt"] is True,329)
        if k=="partial":
            need(e["drained"] is None and paid==deadline and order==len(events)-1,330)
        need(k in {"window_entry","request_boundary","request","queue","generate","trace","tool","checkpoint",
                   "handoff","prepare","execute","cancel","drain","assess","receipt_sync","feedback_appended",
                   "resume","partial","close_after_deadline","stop"},331)
    need(doc["paid_s"]==paid and doc["remaining"]==deadline-paid and doc["session_s"]==native,332)
    need(sent==doc["calls"] and ordinary==doc["ordinary"] and receipts==len(attempts)==doc["submissions"],333)
    need(windows==doc["reached_windows"] and doc["restored"] is bool(restores) and
         len(doc["input_proofs"])==sent,342)
    for entry in doc["decisions"]:
        row=entry.get("point",entry)
        position=row.get("order")
        need(label(position) and position in boundary and
             all(type(row.get(k)) in (int,float) and row[k]==v for k,v in boundary[position].items()),343)
        origin=events[position-1]
        # Full decisions promise both keys. Compact paired projections lack these keys.
        for name in ("run","event"):
            if "point" in entry or name in row:
                need(row.get(name)==origin[name],357)
        if "tree" in row:need(row["tree"]==origin["tree"],355)
        submitted=handoffs.get((origin["episode"],origin["attempt"]))
        if submitted is not None:
            need(position<submitted["order"],356)
            how=submitted["trigger"]
            for flag,value,limit in (("active_edit","edit_s","active_limit"),
                                     ("wall","edit_wall_s","wall_limit")):
                if how==flag and row.get(limit) is not None:
                    need(amount(row[limit]) and submitted[value]>=row[limit],358)
            if how=="wall" and row.get("active_limit") is not None:
                need(amount(row["active_limit"]) and submitted["edit_s"]<row["active_limit"],358)
        if "projected" in entry:
            from opportunity import assess
            need(equal(entry["projected"],assess(**row)),344)
        elif "source_visible_on_request" in row:
            source=row["source_visible_on_request"]
            need(label(source) and position<len(events) and
                 [source,"direct"] in events[position].get("observed",[]),345)
    if "repair_calls" not in doc:
        need(len(doc["decisions"])==len(boundary) and
             [d["point"]["order"] for d in doc["decisions"]]==list(boundary),346)
    else:
        need(len(doc["decisions"])==1 and len(boundary)>1 and
             doc["decisions"][0]["order"]==list(boundary)[1],347)
    for n,a in by_id.items():
        expected_exposure=exposed.get(n,dict(first_delivery=None,delivery_via=None,ordinary_delivery=None,
                                            ordinary_mode=None))
        need(all(equal(a[k],v) for k,v in expected_exposure.items()),334)
        if n not in recorded:
            need(a["closed_at"] is None and a["fresh_evaluation"] is False,335)
    total=sum(a["fresh_evaluation"] is True for a in attempts)
    need(total==doc["fresh"],336)
    if pending:
        need(doc["end"] in ("external_cutoff","unknown_drain"),337)
    return dict(paid_s=paid,native_s=native,outside_native=paid-native,model_attempts=sent,
                submissions=receipts,fresh=total,checkpoints=closes,open_effect=bool(pending))
