// Two-level example: an AXI-like producer subsystem behind an async FIFO.
module fifo_async #(parameter W=8)(input logic wclk_i, rclk_i, rst_ni,
  input logic [W-1:0] wdata_i, input logic wvalid_i, output logic wready_o,
  output logic [W-1:0] rdata_o, output logic rvalid_o, input logic rready_i);
endmodule
module dma(input logic clk_a_i, rst_ni, output logic [31:0] m_axi_awaddr_o,
  output logic m_axi_awvalid_o, input logic m_axi_awready_i);
endmodule
module xbar(input logic clk_a_i, rst_ni, input logic [31:0] s_axi_awaddr_i,
  input logic s_axi_awvalid_i, output logic s_axi_awready_o,
  output logic [7:0] data_o, output logic valid_o, input logic ready_i);
endmodule
module subsys_a(input logic clk_a_i, rst_ni, output logic [7:0] data_o,
  output logic valid_o, input logic ready_i);
  logic [31:0] awaddr; logic awvalid, awready;
  dma  u_dma (.clk_a_i, .rst_ni, .m_axi_awaddr_o(awaddr), .m_axi_awvalid_o(awvalid), .m_axi_awready_i(awready));
  xbar u_xbar(.clk_a_i, .rst_ni, .s_axi_awaddr_i(awaddr), .s_axi_awvalid_i(awvalid), .s_axi_awready_o(awready),
              .data_o, .valid_o, .ready_i);
endmodule
module consumer(input logic clk_b_i, rst_ni, input logic [7:0] data_i, input logic valid_i,
  output logic ready_o, output logic irq_o);
endmodule
module soc_top(input logic clk_a_i, clk_b_i, rst_ni, output logic irq_o);
  logic [7:0] p_data, c_data; logic p_valid, p_ready, c_valid, c_ready;
  subsys_a u_ssa(.clk_a_i, .rst_ni, .data_o(p_data), .valid_o(p_valid), .ready_i(p_ready));
  fifo_async #(.W(8)) u_cdc_fifo(.wclk_i(clk_a_i), .rclk_i(clk_b_i), .rst_ni,
     .wdata_i(p_data), .wvalid_i(p_valid), .wready_o(p_ready),
     .rdata_o(c_data), .rvalid_o(c_valid), .rready_i(c_ready));
  consumer u_cons(.clk_b_i, .rst_ni, .data_i(c_data), .valid_i(c_valid), .ready_o(c_ready), .irq_o(irq_o));
  pll_macro u_pll(.ref_i(clk_a_i), .clk_o());
endmodule
