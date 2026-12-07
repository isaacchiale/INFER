"""A newer live reheal generation stops the older one."""

from app.services.graph_geometry import RehealSuperseded, _live_stop, note_live_reheal


def test_newer_generation_stops_the_older_reheal():
    model_id = "live-reheal-cancel-test"
    note_live_reheal(model_id, 1)
    _live_stop(model_id, 1)()
    note_live_reheal(model_id, 2)
    try:
        _live_stop(model_id, 1)()
        raised = False
    except RehealSuperseded:
        raised = True
    assert raised
    _live_stop(model_id, 2)()
    # An older notice must not rewind the generation and kill the newer heal.
    note_live_reheal(model_id, 1)
    _live_stop(model_id, 2)()
