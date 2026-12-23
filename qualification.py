"""The two-window pause boundary from v61, restricted to Workspace."""
from ledger import check, sha, atomic, rd
from durable import Tape


class PauseForRecovery(BaseException):pass
class PrefixEnd(BaseException):pass


class Rehearsal(Tape):
    def __init__(self,root,contract,clock,paused):
        check(contract["purpose"]=="qualification" and contract["arm"] == "workspace",
              "shortening a full arm forbidden")
        super().__init__(root,contract,clock)
        self.paused=paused
        self.windows=0
        self.compacted=False
        self.restored=False
        self.sealed=(self.root/"qualification.prefix.json").is_file()
        if contract["arm"]=="workspace" and self.sealed:
            check(paused is not None,"sealed rehearsal missing compact checkpoint")
        if contract["arm"]=="workspace" and paused is not None:
            cursor=paused["cursor"]
            check(type(cursor) is int and cursor>0 and paused["origin"]==sha(self.origin)
                  and paused==rd(self.root/"pause.json")
                  and paused["tip"]==sha(rd(self.file(cursor-1,"commit")))
                  and rd(self.file(cursor-1,"body")).get("tag")=="compact-accepted",
                  "unbound compact checkpoint")

    def effect(self,kind,key,perform,**options):
        if kind == "state" and key[0] == "edit-window":
            if self.windows == 2:
                raise PrefixEnd()
            self.windows += 1
        workspace=self.origin["contract"]["arm"]=="workspace"
        if self.sealed or (workspace and self.paused is not None and not self.restored):
            # Never fill in a hole by dispatching a second physical operation.
            check(self.file(self.cursor,"commit").is_file(),"uncommitted prefix during recovery")
        result=super().effect(kind,key,perform,**options)
        if kind=="state" and key[0]=="compact-accepted":
            if workspace:
                check(result.get("status")=="ok" and result.get("tag")==key[0] and
                      result.get("state")==key[1],"uncommitted compact")
                if not self.compacted and self.paused is not None:
                    check(self.cursor==self.paused["cursor"],"not the first compact checkpoint")
            self.compacted=True
            if self.paused is None:
                atomic(self.root/"pause.json",dict(cursor=self.cursor,tip=self.tip,origin=sha(self.origin)))
                raise PauseForRecovery()
        if self.paused and self.cursor==self.paused["cursor"]:
            check(self.compacted and self.tip==self.paused["tip"] and sha(self.origin)==self.paused["origin"],
                  "compact replay mismatch")
            self.restored=True
        return result
