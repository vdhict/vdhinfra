import socket
T = [("live HA LB 172.16.2.237", "172.16.2.237", 8123), ("live HA dns-less host 172.16.3.201 ssh", "172.16.3.201", 22),
     ("mosquitto live ClusterIP name", "mosquitto.home-automation.svc.cluster.local", 1883),
     ("zwave-js-ui", "zwave-js-ui.home-automation.svc.cluster.local", 3000),
     ("LAN 172.16.7.10:7125", "172.16.7.10", 7125), ("internet 1.1.1.1:443", "1.1.1.1", 443),
     ("external name pypi.org", "pypi.org", 443), ("twin broker (allowed, short name)", "mosquitto", 1883)]
for label, h, p in T:
    try:
        s = socket.create_connection((h, p), timeout=4); s.close(); r = "CONNECTED"
    except Exception as e:
        r = "blocked (%s)" % type(e).__name__
    print("%-42s %s" % (label, r))
