# Pressure and density altitude from station pressure and temperature.
# Formulas: National Weather Service, https://www.weather.gov/epz/wxcalc_pressurealtitude
# and https://www.weather.gov/epz/wxcalc_densityaltitude
# Use station pressure (the pressure at the site), not the sea-level altimeter setting.

M_PER_FT = 0.3048
HPA_PER_INHG = 33.8639

def pressure_altitude(pressure):
    """
    Pressure altitude: the altitude in the standard atmosphere with this pressure.

    Parameters:
    pressure (float): Station pressure in hPa.

    Returns:
    float: Pressure altitude in meters.
    """
    return 145366.45 * (1 - (pressure / 1013.25) ** 0.190284) * M_PER_FT

def density_altitude(pressure, temperature):
    """
    Density altitude: the altitude in the standard atmosphere with this air density.
    The drone performs (lift, battery use) as if it were at this altitude.

    Parameters:
    pressure (float): Station pressure in hPa.
    temperature (float): Air temperature in Celsius.

    Returns:
    float: Density altitude in meters.
    """
    pressure_inhg = pressure / HPA_PER_INHG
    temperature_rankine = (temperature + 273.15) * 1.8
    return 145442.16 * (1 - (17.326 * pressure_inhg / temperature_rankine) ** 0.235) * M_PER_FT

def alt_perceived(altitude=None, pressure=1013.25, temperature=15):
    """Density altitude in meters (older name). altitude is not needed when pressure
    is station pressure; kept so older calls still work."""
    return density_altitude(pressure, temperature)
