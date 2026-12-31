using PcJr.Core.Service;
using PcJr.Service;

var builder = Host.CreateApplicationBuilder(args);
builder.Services.AddWindowsService(options =>
{
    options.ServiceName = ServiceProtocol.ServiceName;
});
builder.Services.AddHostedService<PcJrWorker>();

var host = builder.Build();
host.Run();
