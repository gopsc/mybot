# Daemon calls Tick with the default amount. Foreground MT may override it.
@Reflex(Tick)
    @Vars
    name value;
    amount 1;
    @
    @if(amount>0)
        counter.add;
        $(amount);
    @
@
