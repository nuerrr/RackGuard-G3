"""RackGuard emergency procedures: short written steps for each kind of alert (an "EOP" in data center language).

The assistant and the /steps command read them from here, so a person always gets the team's own approved steps and
never steps that a language model made up. Change a step here after the team agrees on it.
Each entry: title, what RackGuard does by itself, what the person does, when to call for help."""

STEPS = {
    "fan": dict(
        title="Main fan of a rack stopped",
        system="Requests backup fan operation and can raise cooling demand.",
        person=["Check in the app that the backup fan is running and the inlet is below 27 °C.",
                "Go to the rack. Look and listen: is the main fan turning, is something blocking it?",
                "Switch off the fan's supply before you touch the fan or its wires.",
                "Have the rack owner check the connector and retest the isolated low-voltage fan circuit.",
                "Wait until the rack shows OK, then write what fixed it with /fixed."],
        call="If backup operation is unconfirmed or inlet is close to 27 °C, call the rack owner and shift lead now."),
    "rack_hot": dict(
        title="Rack too hot",
        system="Requests more airflow when needed. Check the feedback from each available fan.",
        person=["Compare the rack inlets and room temperature. Check the cooling view if multiple racks are hot.",
                "Close open rack doors and remove anything that blocks the air inlet.",
                "Check that the rack fans and the cooling units are really running.",
                "Ask the shift lead to decide how to reduce the load if temperatures keep rising."],
        call="Still rising after 5 minutes: HVAC and the shift lead."),
    "ac_failed": dict(
        title="One cooling unit failed",
        system="Can request more cooling from the available unit.",
        person=["Check that the other unit is running and that the racks stay below 27 °C.",
                "Read the fault on the screen beside the units.",
                "Have the cooling lead isolate and inspect the unit using the team's approved procedure.",
                "After repair, ask the cooling lead to verify its operation."],
        call="Always tell HVAC: there is no spare cooling unit until this one works."),
    "no_cooling": dict(
        title="No cooling at all",
        system="The rack controllers can continue local fan protection while powered.",
        person=["Call HVAC and the shift lead first. Do not wait.",
                "Check the cooling unit status indicators from the outside.",
                "Have the shift lead decide whether to reduce load.",
                "Watch the hottest rack until the cooling is back."],
        call="Immediately: HVAC, shift lead and manager."),
    "mains": dict(
        title="Mains power lost",
        system="Can request a lower demo load and keep monitoring while its supplies are available.",
        person=["Check the power status shown on the dashboard and contact the electrical lead.",
                "Have the electrical lead verify the backup supply and available runtime.",
                "Follow the shift lead's approved shutdown order if needed.",
                "When the power is back, check every rack and both cooling units."],
        call="Electrical engineer and the manager."),
    "node": dict(
        title="A monitoring board is offline",
        system="Shows the last reading as old and does not use it for decisions. A rack board keeps protecting its rack alone.",
        person=["Check the real equipment first: the alarm means we cannot see it, not that it is healthy.",
                "Check the board's power, then the Wi-Fi.",
                "Wait for fresh readings before you close the case."],
        call="Not back after 15 minutes: the network team."),
    "door_open": dict(
        title="A door is open",
        system="Records the time and tells the responsible team.",
        person=["Check who is inside and if there is planned work.",
                "Close the door when the work is finished: an open door also disturbs the cooling."],
        call="Nobody knows who opened it, or it is outside working hours: security."),
    "room_hot": dict(
        title="The room is too warm",
        system="Raises the cooling and warns early.",
        person=["Check the main door and the cooling units.",
                "Check that no warm air is blown back into the room."],
        call="Still above 28 °C after 30 minutes: HVAC."),
}
STEPS["room_humid"] = dict(
    title="The room is too humid",
    system="Only warns. RackGuard has no humidity control.",
    person=["Check that the main door is closed.",
            "Check the cooling units and their drain. Look for water on the floor.",
            "If you see water near electrical equipment, stay away from it and call the electrical engineer."],
    call="Not falling after 30 minutes: HVAC. Water on the floor: HVAC and the electrical engineer now.")
SAME_AS = {"rack_hotspot": "rack_hot", "forecast": "rack_hot", "door_out": "door_open", "door_event": "door_open"}


def find(kind):
    return STEPS.get(SAME_AS.get(kind, kind))


def as_text(kind):
    p = find(kind)
    if p is None:
        return "There are written steps for: " + ", ".join(sorted(STEPS)) + ".\nExample: /steps fan"
    lines = [p["title"].upper(), "RackGuard does by itself: " + p["system"], "You do:"]
    lines += [f"{i}. {step}" for i, step in enumerate(p["person"], 1)]
    return "\n".join(lines + ["Call for help: " + p["call"]])
