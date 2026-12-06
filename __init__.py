from .SectorizationKPIs import SectorizationKPIsPlugin

def classFactory(iface):
    return SectorizationKPIsPlugin(iface)