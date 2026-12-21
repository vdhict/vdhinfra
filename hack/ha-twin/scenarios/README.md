T6 scenarios, one JSON object per file, passed to twin-check.py (stdin line 3). Fields: id; automation (entity id of the
automation under test); given (entity: state, set as mock states on the twin); expect.reaches and expect.not_reaches
(trace paths such as action/1). A scenario whose automation is not on the twin is skipped, so a scenario can be added
together with the change it guards. Only the twin runs these: the twin is isolated and disposable.
