# Detection and victim app

The current browser victim app lives in `static/victim/` and sends alerts to
the stable backend API. Keep sensor fusion, threshold tuning, and CSV logging
in this area rather than in the API routes. The phone UI should call its
existing `onCrash(...)` entry point when detection is implemented.

Offline/SMS compose behavior belongs here as well; the backend/SMS parser
contract should be agreed with the backend owner before adding an endpoint.
