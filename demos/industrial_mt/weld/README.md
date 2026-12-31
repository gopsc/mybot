# Dual-station spot welding

Two coupons sit 150 mm from the rotary axis. In each parallel round the table moves for 350 ms and the head reports its retracted position. After two rounds MT checks alignment, commands a squeeze for 160 ms, then calls the SQL-imported Watch reflex. Its trigger samples the press without stepping time. The controller returns force and power, also available through a 5 ms wall-clock watchdog. The deterministic control path samples directly so scheduler timing cannot select a pulse.

Only a measured force in the inclusive 18–30 N band enables power. Standard runs A then B for 100 and 120 ms. Reverse runs B then A for 80 and 90 ms. Short stroke leaves a 3 mm gap at B and must emit fault 99 with no second pulse. A first-order actuator models power supply lag. The experiment measures force and programmed electrical dwell. Metallurgical bonding is outside this model.
